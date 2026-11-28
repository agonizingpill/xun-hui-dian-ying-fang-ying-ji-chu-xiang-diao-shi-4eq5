import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix='booth-test-')
os.environ['DATABASE_URL'] = f'sqlite:///{_TMP}/test.db'
os.environ['REDIS_URL'] = 'redis://127.0.0.1:6379/0'
os.environ['JWT_SECRET'] = 'test-secret'
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from core.db import engine, metadata, transaction  # noqa: E402
from domain.booth_tables import booths, measurements, receipts, utcnow  # noqa: E402

OPERATOR = {'sub': 'operator@demo.test', 'role': 'operator'}
REVIEWER = {'sub': 'reviewer@demo.test', 'role': 'reviewer'}


@pytest.fixture()
def db():
    metadata.drop_all(engine)
    metadata.create_all(engine)
    return helpers


class helpers:
    @staticmethod
    def booth(code, circuit, revision=1, state='powered'):
        with transaction() as conn:
            conn.execute(booths.insert().values(
                code=code, venue='测试场 ' + code, projector='RIG-T', mount='PL',
                title_card='GRID-1', show_slot='11-24 19:30', state=state,
                receipt_revision=revision))
            conn.execute(receipts.insert().values(
                code=f'{code}-{revision}', booth_code=code, revision=revision,
                circuit=circuit, voltage=220, earth=1, breakers=0, valid=1,
                signed_by=OPERATOR['sub']))

    @staticmethod
    def measure(code, booth_code, revision=1, probability=.9, artifact='flicker', at=None):
        with transaction() as conn:
            conn.execute(measurements.insert().values(
                code=code, booth_code=booth_code, card='GRID-1',
                receipt_revision=revision, optical_epoch=0, edge_loss=.1, color_error=.1,
                flicker_index=.9, frame_var=.1, artifact=artifact, probability=probability,
                votes={}, model_version='test-v1', compute_token='token-' + code,
                measured_by=OPERATOR['sub'], signed_at=at or utcnow()))

    @staticmethod
    def reroute(booth_code, revision, circuit):
        """放映位签新回执（换新配电箱），旧回执保持不变。"""
        with transaction() as conn:
            conn.execute(receipts.insert().values(
                code=f'{booth_code}-{revision}', booth_code=booth_code, revision=revision,
                circuit=circuit, voltage=221, earth=1, breakers=0, valid=1,
                signed_by=OPERATOR['sub']))
            conn.execute(booths.update().where(booths.c.code == booth_code)
                         .values(receipt_revision=revision))
