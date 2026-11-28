from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import func, select

from core.audit import record
from core.db import lookup, records, transaction
from domain.booth_tables import measurements, receipts, utcnow
from domain.investigation_tables import evidence, tickets
from domain.states import Artifact, TicketState

MIN_CONFIDENCE = .8
WINDOW = timedelta(minutes=10)
ACTIVE = (TicketState.OPEN, TicketState.CLAIMED)
REVOKE_REASON = '箱号改正后证据不足两台放映机'


def box_index(conn):
    """(放映位, 回执版本) -> 配电箱回路。检测归箱以当时那张验电回执的当前箱号为准。"""
    return {(row['booth_code'], row['revision']): row['circuit']
            for row in conn.execute(select(receipts)).mappings()}


def flicker_alarms(conn):
    rows = conn.execute(select(measurements).where(
        measurements.c.artifact == Artifact.FLICKER,
        measurements.c.probability >= MIN_CONFIDENCE)).mappings()
    return [dict(row) for row in rows]


def qualifying_pair(alarms):
    """两台放映机、签入间隔不超过十分钟的首对闪变证据。"""
    ordered = sorted(alarms, key=lambda row: (row['signed_at'], row['code']))
    for later in range(len(ordered)):
        for earlier in range(later - 1, -1, -1):
            first, second = ordered[earlier], ordered[later]
            if second['signed_at'] - first['signed_at'] > WINDOW:
                break
            if first['booth_code'] != second['booth_code']:
                return first, second
    return None


def consumed_codes(conn):
    """结单用过的检测，不再触发开单。"""
    rows = conn.execute(select(evidence.c.measurement_code)
                        .join(tickets, tickets.c.code == evidence.c.ticket_code)
                        .where(tickets.c.state == TicketState.CLOSED)).scalars()
    return set(rows)


def alarms_on(conn, circuit, index):
    consumed = consumed_codes(conn)
    return [row for row in flicker_alarms(conn)
            if index.get((row['booth_code'], row['receipt_revision'])) == circuit
            and row['code'] not in consumed]


def active_ticket(conn, circuit, lock=False):
    statement = select(tickets).where(tickets.c.active_key == circuit)
    if lock:
        statement = statement.with_for_update()
    row = conn.execute(statement).mappings().first()
    return dict(row) if row else None


def evidence_codes(conn, ticket_code):
    return set(conn.execute(select(evidence.c.measurement_code)
                            .where(evidence.c.ticket_code == ticket_code)).scalars())


def attach(conn, ticket_code, alarm_codes):
    now = utcnow()
    for code in alarm_codes:
        conn.execute(evidence.insert().values(ticket_code=ticket_code, measurement_code=code,
                                              attached_at=now))


def next_code(conn, circuit):
    seq = conn.scalar(select(func.count()).select_from(tickets)
                      .where(tickets.c.circuit == circuit)) + 1
    return f'INV-{circuit}-{seq}'


def evaluate_box(conn, circuit, user, index=None):
    """重评一个配电箱：够条件开单、未结单补证、缺证撤单。幂等，可安全重试。"""
    index = index if index is not None else box_index(conn)
    outcome = {'circuit': circuit, 'ticket': None, 'opened': None, 'appended': [], 'revoked': None}
    candidates = alarms_on(conn, circuit, index)
    ticket = active_ticket(conn, circuit, lock=True)
    if ticket is None:
        pair = qualifying_pair(candidates)
        if pair:
            code = next_code(conn, circuit)
            conn.execute(tickets.insert().values(code=code, circuit=circuit, state=TicketState.OPEN,
                                                 active_key=circuit, opened_by=user['sub'],
                                                 opened_at=utcnow()))
            attach(conn, code, [row['code'] for row in candidates])
            record(conn, user, f'investigate:{code}:{circuit}')
            outcome.update(ticket=code, opened=code, appended=[row['code'] for row in candidates])
        return outcome
    outcome['ticket'] = ticket['code']
    attached = evidence_codes(conn, ticket['code'])
    effective = [row for row in flicker_alarms(conn) if row['code'] in attached
                 and index.get((row['booth_code'], row['receipt_revision'])) == circuit]
    if not qualifying_pair(effective):
        conn.execute(tickets.update().where(tickets.c.code == ticket['code'])
                     .values(state=TicketState.REVOKED, active_key=None,
                             revoked_by=user['sub'], revoked_at=utcnow(),
                             revoke_reason=REVOKE_REASON))
        record(conn, user, f'revoke:{ticket["code"]}:{circuit}')
        outcome.update(ticket=None, revoked=ticket['code'])
        return outcome
    fresh = [row['code'] for row in candidates if row['code'] not in attached]
    if fresh:
        attach(conn, ticket['code'], fresh)
        record(conn, user, f'evidence:{ticket["code"]}:{len(fresh)}')
        outcome['appended'] = fresh
    return outcome


def claim(code, user):
    with transaction() as conn:
        ticket = lookup(conn, tickets, code, lock=True)
        if ticket['state'] != TicketState.OPEN:
            raise HTTPException(409, '排查单不在待领状态，可能已被领走或撤单')
        conn.execute(tickets.update().where(tickets.c.code == code)
                     .values(state=TicketState.CLAIMED, claimed_by=user['sub'], claimed_at=utcnow()))
        record(conn, user, f'claim:{code}')
        return lookup(conn, tickets, code)


def close(code, form, user):
    with transaction() as conn:
        ticket = lookup(conn, tickets, code, lock=True)
        if ticket['state'] != TicketState.CLAIMED:
            raise HTTPException(409, '请先领单再结单')
        conn.execute(tickets.update().where(tickets.c.code == code)
                     .values(state=TicketState.CLOSED, active_key=None,
                             closed_by=user['sub'], closed_at=utcnow(), note=form.note))
        record(conn, user, f'close:{code}')
        return lookup(conn, tickets, code)


def correct_circuit(code, form, user):
    """复核员改正验电回执上错填的箱号，两箱在同一事务里更新。

    中断后重试安全：回执已是目标箱号时只把该箱没办完的重评一遍，
    未结单唯一约束与证据主键保证不会重复开单、重复记证。
    """
    with transaction() as conn:
        receipt = lookup(conn, receipts, code, lock=True)
        old = receipt['circuit']
        outcomes = []
        if old != form.circuit:
            conn.execute(receipts.update().where(receipts.c.code == code)
                         .values(circuit=form.circuit))
            record(conn, user, f'recircuit:{code}:{old}->{form.circuit}')
            index = box_index(conn)
            outcomes.append(evaluate_box(conn, old, user, index))
            outcomes.append(evaluate_box(conn, form.circuit, user, index))
        else:
            outcomes.append(evaluate_box(conn, form.circuit, user))
        return {'receipt': lookup(conn, receipts, code), 'outcomes': outcomes}


def ticket_board(conn):
    index = box_index(conn)
    reports = {row['code']: dict(row) for row in conn.execute(select(measurements)).mappings()}
    linked = {}
    for row in conn.execute(select(evidence)).mappings():
        report = reports.get(row['measurement_code'])
        linked.setdefault(row['ticket_code'], []).append({
            'measurement': row['measurement_code'],
            'booth_code': report['booth_code'] if report else None,
            'probability': report['probability'] if report else None,
            'signed_at': report['signed_at'] if report else None,
            'circuit': (index.get((report['booth_code'], report['receipt_revision']))
                        if report else None),
        })
    board = []
    for row in records(conn, tickets):
        item = dict(row)
        item['evidence'] = sorted(linked.get(row['code'], []),
                                  key=lambda line: (line['signed_at'] is None, line['signed_at'],
                                                    line['measurement']))
        board.append(item)
    return board
