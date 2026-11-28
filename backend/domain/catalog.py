from core.db import lookup, records, transaction
from domain.booth_tables import booths, measurements, receipts
from domain.investigation import ticket_board
from domain.lens_tables import lenses, loans

__all__ = ['lookup', 'records', 'transaction', 'power_board', 'report_board', 'cabinet', 'active_loan']


def power_board():
    with transaction() as conn:
        return {'booths': records(conn, booths), 'receipts': records(conn, receipts),
                'tickets': ticket_board(conn)}


def report_board(booth_code):
    with transaction() as conn:
        booth = lookup(conn, booths, booth_code)
        reports = records(conn, measurements, (measurements.c.booth_code == booth_code,))
        loan = active_loan(conn, booth_code)
        return {'booth': booth, 'reports': reports, 'active_loan': loan}


def cabinet():
    with transaction() as conn:
        return {'lenses': records(conn, lenses), 'loans': records(conn, loans)}


def active_loan(conn, booth_code):
    rows = records(conn, loans, (loans.c.booth_code == booth_code, loans.c.state == 'active'), 1)
    return rows[0] if rows else None
