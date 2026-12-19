"""vehicles keyed by autopilot CPU id: status, type, picture; any-vehicle upload tokens

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('vehicles', schema=None) as batch_op:
        batch_op.add_column(sa.Column('status', sa.String(length=16), nullable=False, server_default='active'))
        batch_op.add_column(sa.Column('vehicle_type', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('image_key', sa.String(length=255), nullable=True))
        batch_op.drop_column('sysid')

    with op.batch_alter_table('upload_tokens', schema=None) as batch_op:
        batch_op.alter_column('vehicle_id', existing_type=sa.Integer(), nullable=True)

    op.create_table('vehicle_autopilots',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('vehicle_id', sa.Integer(), nullable=False),
    sa.Column('cpu_id', sa.String(length=64), nullable=False),
    sa.Column('board', sa.String(length=64), nullable=False),
    sa.Column('first_seen', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_seen', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['vehicle_id'], ['vehicles.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('vehicle_id', 'cpu_id')
    )
    with op.batch_alter_table('vehicle_autopilots', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_vehicle_autopilots_cpu_id'), ['cpu_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_vehicle_autopilots_vehicle_id'), ['vehicle_id'], unique=False)


def downgrade() -> None:
    op.drop_table('vehicle_autopilots')
    with op.batch_alter_table('upload_tokens', schema=None) as batch_op:
        batch_op.alter_column('vehicle_id', existing_type=sa.Integer(), nullable=False)
    with op.batch_alter_table('vehicles', schema=None) as batch_op:
        batch_op.add_column(sa.Column('sysid', sa.Integer(), nullable=True))
        batch_op.drop_column('image_key')
        batch_op.drop_column('vehicle_type')
        batch_op.drop_column('status')
