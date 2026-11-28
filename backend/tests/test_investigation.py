from datetime import timedelta
from hashlib import md5

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from core.db import transaction
from domain import investigation, measurement
from domain.booth_tables import utcnow
from domain.investigation import (active_ticket, evaluate_box, qualifying_pair, ticket_board)
from domain.investigation_tables import evidence, tickets
from domain.schema import Recircuit, SaveCard, TicketClose
from conftest import OPERATOR, REVIEWER


def ticket(code):
    with transaction() as conn:
        row = conn.execute(select(tickets).where(tickets.c.code == code)).mappings().first()
        return dict(row) if row else None


def ticket_count():
    with transaction() as conn:
        return conn.scalar(select(func.count()).select_from(tickets))


def evidence_of(code):
    with transaction() as conn:
        return set(conn.execute(select(evidence.c.measurement_code)
                                .where(evidence.c.ticket_code == code)).scalars())


def save_flicker(monkeypatch, code, booth_code, probability=.9):
    """走真实签入路径：计算结果打桩，其余与线上一致。"""
    def fake_result(user, token):
        return {'input': {'booth_code': booth_code, 'receipt_revision': 1, 'optical_epoch': 0,
                          'card': 'GRID-1', 'source_measurement': None,
                          'sensors': {'edge_loss': .1, 'color_error': .1,
                                      'flicker_index': .9, 'frame_var': .1}},
                'result': {'artifact': 'flicker', 'probability': probability,
                           'model_version': 'test-v1', 'votes': {}}}
    monkeypatch.setattr(measurement, 'result', fake_result)
    return measurement.save(SaveCard(code=code, token=md5(code.encode()).hexdigest()), OPERATOR)


def test_pair_within_window_opens_ticket(db, monkeypatch):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    first = save_flicker(monkeypatch, 'RD-A1', 'LM-A')
    assert first['ticket'] is None
    assert ticket_count() == 0
    second = save_flicker(monkeypatch, 'RD-B1', 'LM-B')
    assert second['ticket'] == 'INV-BOX-01-1'
    opened = ticket('INV-BOX-01-1')
    assert opened['state'] == 'open' and opened['circuit'] == 'BOX-01'
    assert opened['active_key'] == 'BOX-01'
    assert evidence_of('INV-BOX-01-1') == {'RD-A1', 'RD-B1'}


def test_open_ticket_appends_evidence(db, monkeypatch):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    save_flicker(monkeypatch, 'RD-A1', 'LM-A')
    save_flicker(monkeypatch, 'RD-B1', 'LM-B')
    third = save_flicker(monkeypatch, 'RD-A2', 'LM-A')
    assert third['ticket'] == 'INV-BOX-01-1'
    assert ticket_count() == 1
    assert evidence_of('INV-BOX-01-1') == {'RD-A1', 'RD-B1', 'RD-A2'}


def test_closed_ticket_consumes_evidence(db, monkeypatch):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    save_flicker(monkeypatch, 'RD-A1', 'LM-A')
    save_flicker(monkeypatch, 'RD-B1', 'LM-B')
    investigation.claim('INV-BOX-01-1', OPERATOR)
    investigation.close('INV-BOX-01-1', TicketClose(note='已更换开关'), OPERATOR)
    closed = ticket('INV-BOX-01-1')
    assert closed['state'] == 'closed' and closed['active_key'] is None
    assert closed['note'] == '已更换开关'
    # 旧证据不再触发：新来一条单证据不开单
    lone = save_flicker(monkeypatch, 'RD-A3', 'LM-A')
    assert lone['ticket'] is None
    assert ticket_count() == 1
    # 再来一条新证据，两台凑齐才开新单，且只用新证据
    fourth = save_flicker(monkeypatch, 'RD-B3', 'LM-B')
    assert fourth['ticket'] == 'INV-BOX-01-2'
    assert evidence_of('INV-BOX-01-2') == {'RD-A3', 'RD-B3'}


def test_claim_close_state_machine(db, monkeypatch):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    save_flicker(monkeypatch, 'RD-A1', 'LM-A')
    save_flicker(monkeypatch, 'RD-B1', 'LM-B')
    with pytest.raises(HTTPException) as err:
        investigation.close('INV-BOX-01-1', TicketClose(), OPERATOR)
    assert err.value.status_code == 409
    claimed = investigation.claim('INV-BOX-01-1', OPERATOR)
    assert claimed['state'] == 'claimed' and claimed['claimed_by'] == OPERATOR['sub']
    with pytest.raises(HTTPException) as err:
        investigation.claim('INV-BOX-01-1', REVIEWER)
    assert err.value.status_code == 409
    closed = investigation.close('INV-BOX-01-1', TicketClose(), OPERATOR)
    assert closed['state'] == 'closed'
    with pytest.raises(HTTPException):
        investigation.claim('INV-BOX-01-1', OPERATOR)


def test_same_booth_pair_does_not_open(db):
    db.booth('LM-A', 'BOX-01')
    db.measure('RD-A1', 'LM-A')
    db.measure('RD-A2', 'LM-A')
    with transaction() as conn:
        outcome = evaluate_box(conn, 'BOX-01', OPERATOR)
    assert outcome['opened'] is None and ticket_count() == 0


def test_low_confidence_does_not_open(db):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    db.measure('RD-A1', 'LM-A', probability=.79)
    db.measure('RD-B1', 'LM-B', probability=.95)
    with transaction() as conn:
        outcome = evaluate_box(conn, 'BOX-01', OPERATOR)
    assert outcome['opened'] is None and ticket_count() == 0


def test_window_boundary(db):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    t0 = utcnow()
    db.measure('RD-A1', 'LM-A', at=t0)
    db.measure('RD-B1', 'LM-B', at=t0 + timedelta(minutes=10, seconds=1))
    with transaction() as conn:
        assert evaluate_box(conn, 'BOX-01', OPERATOR)['opened'] is None
    db.measure('RD-A2', 'LM-A', at=t0 + timedelta(minutes=19))
    with transaction() as conn:
        outcome = evaluate_box(conn, 'BOX-01', OPERATOR)
    assert outcome['opened'] == 'INV-BOX-01-1'
    assert evidence_of('INV-BOX-01-1') == {'RD-A1', 'RD-B1', 'RD-A2'}


def test_measurement_follows_its_own_receipt(db):
    db.booth('LM-A', 'BOX-01')
    db.measure('RD-A1', 'LM-A', revision=1)
    db.reroute('LM-A', 2, 'BOX-07')
    with transaction() as conn:
        index = investigation.box_index(conn)
        assert index[('LM-A', 1)] == 'BOX-01'
        assert index[('LM-A', 2)] == 'BOX-07'
        # 新箱上没有这条检测
        assert evaluate_box(conn, 'BOX-07', OPERATOR)['opened'] is None


def test_correction_revokes_and_reopens(db):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    db.booth('LM-C', 'BOX-02')
    db.measure('RD-A1', 'LM-A')
    db.measure('RD-B1', 'LM-B')
    with transaction() as conn:
        assert evaluate_box(conn, 'BOX-01', OPERATOR)['opened'] == 'INV-BOX-01-1'
    investigation.claim('INV-BOX-01-1', OPERATOR)
    db.measure('RD-C1', 'LM-C')
    # 复核员发现 LM-B 的回执箱号错填，应归 BOX-02
    result = investigation.correct_circuit('LM-B-1', Recircuit(circuit='BOX-02'), REVIEWER)
    assert result['receipt']['circuit'] == 'BOX-02'
    by_circuit = {out['circuit']: out for out in result['outcomes']}
    assert by_circuit['BOX-01']['revoked'] == 'INV-BOX-01-1'
    assert by_circuit['BOX-02']['opened'] == 'INV-BOX-02-1'
    assert set(by_circuit['BOX-02']['appended']) == {'RD-B1', 'RD-C1'}
    revoked = ticket('INV-BOX-01-1')
    assert revoked['state'] == 'revoked' and revoked['active_key'] is None
    assert revoked['claimed_by'] == OPERATOR['sub']
    assert evidence_of('INV-BOX-02-1') == {'RD-B1', 'RD-C1'}


def test_correction_keeps_ticket_when_pair_survives(db):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    db.booth('LM-C', 'BOX-01')
    db.measure('RD-A1', 'LM-A')
    db.measure('RD-B1', 'LM-B')
    db.measure('RD-C1', 'LM-C')
    with transaction() as conn:
        evaluate_box(conn, 'BOX-01', OPERATOR)
    # 改走 LM-C 的回执后，BOX-01 仍有 RD-A1、RD-B1 成对，原单保留；BOX-09 只有单证据不开单
    result = investigation.correct_circuit('LM-C-1', Recircuit(circuit='BOX-09'), REVIEWER)
    by_circuit = {out['circuit']: out for out in result['outcomes']}
    assert by_circuit['BOX-01']['revoked'] is None
    assert ticket('INV-BOX-01-1')['state'] == 'open'
    assert by_circuit['BOX-09']['opened'] is None  # 单证据不开单


def test_correction_appends_to_existing_ticket(db):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    db.booth('LM-C', 'BOX-02')
    db.booth('LM-D', 'BOX-02')
    db.measure('RD-A1', 'LM-A')
    db.measure('RD-B1', 'LM-B')
    db.measure('RD-C1', 'LM-C')
    db.measure('RD-D1', 'LM-D')
    with transaction() as conn:
        evaluate_box(conn, 'BOX-01', OPERATOR)
        evaluate_box(conn, 'BOX-02', OPERATOR)
    assert ticket('INV-BOX-02-1')['state'] == 'open'
    # LM-B 的回执改归 BOX-02：旧箱撤单，证据并入新箱未结单
    result = investigation.correct_circuit('LM-B-1', Recircuit(circuit='BOX-02'), REVIEWER)
    by_circuit = {out['circuit']: out for out in result['outcomes']}
    assert by_circuit['BOX-01']['revoked'] == 'INV-BOX-01-1'
    assert by_circuit['BOX-02']['opened'] is None
    assert by_circuit['BOX-02']['appended'] == ['RD-B1']
    assert ticket_count() == 2
    assert evidence_of('INV-BOX-02-1') == {'RD-C1', 'RD-D1', 'RD-B1'}


def test_correction_retry_is_idempotent(db):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    db.booth('LM-C', 'BOX-02')
    db.measure('RD-A1', 'LM-A')
    db.measure('RD-B1', 'LM-B')
    db.measure('RD-C1', 'LM-C')
    with transaction() as conn:
        evaluate_box(conn, 'BOX-01', OPERATOR)
    first = investigation.correct_circuit('LM-B-1', Recircuit(circuit='BOX-02'), REVIEWER)
    assert ticket_count() == 2
    # 中断后重试：回执已是目标箱号，接着办但不重复开单、不重复记证
    retry = investigation.correct_circuit('LM-B-1', Recircuit(circuit='BOX-02'), REVIEWER)
    assert ticket_count() == 2
    assert all(out['opened'] is None for out in retry['outcomes'])
    assert evidence_of('INV-BOX-02-1') == {'RD-B1', 'RD-C1'}
    assert ticket('INV-BOX-01-1')['state'] == 'revoked'
    again = investigation.correct_circuit('LM-B-1', Recircuit(circuit='BOX-02'), REVIEWER)
    assert ticket_count() == 2
    assert all(out['revoked'] is None for out in again['outcomes'])


def test_revoked_ticket_stays_visible_to_claimer(db):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')
    db.measure('RD-A1', 'LM-A')
    db.measure('RD-B1', 'LM-B')
    with transaction() as conn:
        evaluate_box(conn, 'BOX-01', OPERATOR)
    investigation.claim('INV-BOX-01-1', OPERATOR)
    investigation.correct_circuit('LM-B-1', Recircuit(circuit='BOX-02'), REVIEWER)
    with transaction() as conn:
        board = ticket_board(conn)
    revoked = [row for row in board if row['code'] == 'INV-BOX-01-1']
    assert len(revoked) == 1
    row = revoked[0]
    assert row['state'] == 'revoked'
    assert row['claimed_by'] == OPERATOR['sub']
    assert row['revoked_by'] == REVIEWER['sub']
    moved = [line for line in row['evidence'] if line['measurement'] == 'RD-B1']
    assert moved[0]['circuit'] == 'BOX-02'


def test_non_flicker_signin_opens_nothing(db, monkeypatch):
    db.booth('LM-A', 'BOX-01')
    db.booth('LM-B', 'BOX-01')

    def fake_clean(user, token):
        return {'input': {'booth_code': 'LM-A', 'receipt_revision': 1, 'optical_epoch': 0,
                          'card': 'GRID-1', 'source_measurement': None,
                          'sensors': {'edge_loss': .1, 'color_error': .1,
                                      'flicker_index': .1, 'frame_var': .1}},
                'result': {'artifact': 'clean', 'probability': .95,
                           'model_version': 'test-v1', 'votes': {}}}
    monkeypatch.setattr(measurement, 'result', fake_clean)
    row = measurement.save(SaveCard(code='RD-OK', token='1' * 32), OPERATOR)
    assert row['ticket'] is None
    db.measure('RD-B1', 'LM-B')
    with transaction() as conn:
        assert evaluate_box(conn, 'BOX-01', OPERATOR)['opened'] is None


def test_qualifying_pair_pure():
    t0 = utcnow()
    rows = lambda code, booth, at: {'code': code, 'booth_code': booth, 'signed_at': at}
    assert qualifying_pair([]) is None
    pair = qualifying_pair([rows('B', 'LM-B', t0 + timedelta(minutes=3)),
                            rows('A', 'LM-A', t0)])
    assert {row['code'] for row in pair} == {'A', 'B'}
    assert qualifying_pair([rows('A', 'LM-A', t0),
                            rows('B', 'LM-B', t0 + timedelta(minutes=11))]) is None
