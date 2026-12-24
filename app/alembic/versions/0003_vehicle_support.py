"""each vehicle's SupportProxy entry

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('vehicle_support',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('vehicle_id', sa.Integer(), nullable=False),
    sa.Column('port1', sa.Integer(), nullable=False),
    sa.Column('port2', sa.Integer(), nullable=False),
    sa.Column('video_ports', sa.JSON(), nullable=False),
    sa.Column('passphrase_enc', sa.String(length=255), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['vehicle_id'], ['vehicles.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('vehicle_id')
    )


def downgrade() -> None:
    op.drop_table('vehicle_support')
