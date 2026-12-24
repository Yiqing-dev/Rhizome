# SPDX-License-Identifier: Apache-2.0
"""Backlog of the scans for shared ideas and relations. What is in the library already is left to a scan
the user starts: only what comes later is looked at in the background.

Revision ID: 0008
Revises: 0007
"""
import json
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'discovery_state',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('task', sa.String(32), nullable=False),
        sa.Column('source_key', sa.String(255), nullable=False),
        sa.Column('source_revision', sa.String(64), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('retry_count', sa.Integer(), nullable=False),
        sa.Column('result_ref', sa.JSON(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('task', 'source_key', 'source_revision', name='uq_discovery_state'),
    )
    op.create_index('ix_discovery_state_task', 'discovery_state', ['task', 'status'])
    conn = op.get_bind()
    if conn.execute(sa.text('select 1 from entity limit 1')).first() is not None:
        now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        kv = sa.table('kv', sa.column('k', sa.String), sa.column('v', sa.JSON))
        if conn.execute(sa.text("select 1 from kv where k = 'discovery_baseline'")).first() is None:
            last = conn.execute(sa.text("select v from kv where k = 'last_synthesis'")).scalar()
            last = json.loads(last) if isinstance(last, str) else last
            op.bulk_insert(kv, [{'k': 'discovery_baseline', 'v': {'at': now, 'synthesis': (last or {}).get('at')}}])


def downgrade() -> None:
    op.drop_table('discovery_state')
    op.execute("delete from kv where k = 'discovery_baseline'")
