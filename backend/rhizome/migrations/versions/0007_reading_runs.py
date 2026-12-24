# SPDX-License-Identifier: Apache-2.0
"""Reading runs: one row per started reading of a paper, one per attempt at a stage of it

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'reading_run',
        sa.Column('run_id', sa.String(64), primary_key=True),
        sa.Column('request_id', sa.String(160), nullable=False, unique=True),
        sa.Column('mode', sa.String(16), nullable=False),
        sa.Column('work_key', sa.String(255), nullable=True),
        sa.Column('input_manifest', sa.JSON(), nullable=False),
        sa.Column('prompt_versions', sa.JSON(), nullable=False),
        sa.Column('params', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('error_code', sa.String(32), nullable=True),
        sa.Column('budget', sa.JSON(), nullable=False),
        sa.Column('usage', sa.JSON(), nullable=False),
        sa.Column('result', sa.JSON(), nullable=True),
        sa.Column('output_extraction_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    for col in ('work_key', 'status', 'output_extraction_id'):
        op.create_index(f'ix_reading_run_{col}', 'reading_run', [col])
    op.create_table(
        'reading_stage',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('run_id', sa.String(64), nullable=False),
        sa.Column('stage', sa.String(16), nullable=False),
        sa.Column('input_hash', sa.String(64), nullable=False),
        sa.Column('attempt', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('artifact_sha', sa.String(64), nullable=True),
        sa.Column('provider_request_id', sa.String(128), nullable=True),
        sa.Column('usage', sa.JSON(), nullable=False),
        sa.Column('error_code', sa.String(32), nullable=True),
        sa.Column('started_at', sa.DateTime(), nullable=False),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.UniqueConstraint('run_id', 'stage', 'input_hash', 'attempt', name='uq_reading_stage'),
    )


def downgrade() -> None:
    op.drop_table('reading_stage')
    op.drop_table('reading_run')
