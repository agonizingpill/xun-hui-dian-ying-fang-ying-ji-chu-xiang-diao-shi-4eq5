from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, PrimaryKeyConstraint, String, Table
from core.db import metadata

tickets = Table(
    'box_investigations', metadata,
    Column('code', String(36), primary_key=True),
    Column('circuit', String(24), nullable=False),
    Column('state', String(12), nullable=False, default='open'),
    # 未结（待领/处理中）时等于配电箱回路，结单或撤单后置空；唯一约束保证同箱只有一张未结单
    Column('active_key', String(24), unique=True),
    Column('opened_by', String(90), nullable=False),
    Column('opened_at', DateTime, nullable=False),
    Column('claimed_by', String(90)),
    Column('claimed_at', DateTime),
    Column('closed_by', String(90)),
    Column('closed_at', DateTime),
    Column('note', String(160)),
    Column('revoked_by', String(90)),
    Column('revoked_at', DateTime),
    Column('revoke_reason', String(160)),
    CheckConstraint("state IN ('open','claimed','closed','revoked')"),
)

evidence = Table(
    'investigation_evidence', metadata,
    Column('ticket_code', String(36), ForeignKey('box_investigations.code'), nullable=False),
    Column('measurement_code', String(24), ForeignKey('card_measurements.code'), nullable=False),
    Column('attached_at', DateTime, nullable=False),
    PrimaryKeyConstraint('ticket_code', 'measurement_code'),
)
