# SPDX-License-Identifier: Apache-2.0
"""Searchable evidence: document_link, document_chunk, chunk_embedding and chunk_fts

Tables only. What goes into them is derived from stored exports and files afterwards, by the app or
the first command that opens the library (pipeline/evidence_index.py), never inside this migration.

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'document_link',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('link_key', sa.String(64), nullable=False, unique=True),
        sa.Column('work_key', sa.String(255), nullable=False),
        sa.Column('owner_key', sa.String(255), nullable=False),
        sa.Column('rxf_sha', sa.String(64), nullable=True),
        sa.Column('extraction_id', sa.Integer(), nullable=True),
        sa.Column('run_id', sa.String(64), nullable=True),
        sa.Column('raw_sha', sa.String(64), nullable=False),
        sa.Column('role', sa.String(16), nullable=False),
        sa.Column('doc', sa.String(32), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('mime', sa.String(64), nullable=True),
        sa.Column('parent_sha', sa.String(64), nullable=True),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('detail', sa.JSON(), nullable=False),
        sa.Column('parser_version', sa.String(64), nullable=True),
        sa.Column('generation', sa.Integer(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_document_link_work', 'document_link', ['work_key', 'role'])
    for col in ('extraction_id', 'run_id', 'raw_sha', 'status'):
        op.create_index(f'ix_document_link_{col}', 'document_link', [col])
    op.create_table(
        'document_chunk',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('chunk_key', sa.String(64), nullable=False, unique=True),
        sa.Column('work_key', sa.String(255), nullable=False),
        sa.Column('entity_key', sa.String(255), nullable=True),
        sa.Column('extraction_id', sa.Integer(), nullable=True),
        sa.Column('link_key', sa.String(64), nullable=True),
        sa.Column('source_kind', sa.String(16), nullable=False),
        sa.Column('source_sha', sa.String(64), nullable=True),
        sa.Column('item_path', sa.String(255), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('locator_json', sa.JSON(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('text_hash', sa.String(64), nullable=False),
        sa.Column('meta_json', sa.JSON(), nullable=False),
        sa.Column('parser_version', sa.String(64), nullable=False),
        sa.Column('generation', sa.Integer(), nullable=False),
    )
    op.create_index('ix_document_chunk_work', 'document_chunk', ['work_key', 'source_kind'])
    for col in ('entity_key', 'extraction_id', 'link_key', 'source_kind', 'source_sha'):
        op.create_index(f'ix_document_chunk_{col}', 'document_chunk', [col])
    op.create_table(
        'chunk_embedding',
        sa.Column('chunk_key', sa.String(64), primary_key=True),
        sa.Column('model', sa.String(64), primary_key=True),
        sa.Column('text_hash', sa.String(64), nullable=False),
        sa.Column('dim', sa.Integer(), nullable=False),
        sa.Column('vec', sa.LargeBinary(), nullable=False),
    )
    op.create_index('ix_chunk_embedding_text', 'chunk_embedding', ['text_hash', 'model'])
    if op.get_bind().dialect.name == "sqlite":
        from rhizome.pipeline.evidence_index import create_fts

        create_fts(op.get_bind())


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        from rhizome.pipeline.evidence_index import drop_fts

        drop_fts(op.get_bind())
    op.drop_table('chunk_embedding')
    op.drop_table('document_chunk')
    op.drop_table('document_link')
