"""A form may lock on the phones, and require a login in a crowdsourcing
project

Revision ID: 5f8a32431a7a
Revises: 2c68c9a88609
Create Date: 2026-12-09

Two settings of a form, on its Edit page, that the phones read at each
form-list fetch, so that neither needs a new version
(docs/form_lock/formshare_collect.md):

- odkform.form_lock: 1 when FormShare Collect asks for the phone's own unlock
  (fingerprint, face, PIN, pattern or password) each time the form opens. The
  form list says so with <fs:lock>device</fs:lock>.
- odkform.form_requireslogin: 1 when, in a crowdsourcing project, the form
  takes submissions only from its assistants who can submit, signed in as in
  a project without crowdsourcing (owner, 2026-12-08). The form list says so
  with <fs:requires_login>assistant</fs:requires_login>.

Both start at 0 for every form, which is how every form behaved before.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "5f8a32431a7a"
down_revision = "2c68c9a88609"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "odkform",
        sa.Column(
            "form_lock", sa.INTEGER(), server_default=sa.text("'0'"), nullable=True
        ),
    )
    op.add_column(
        "odkform",
        sa.Column(
            "form_requireslogin",
            sa.INTEGER(),
            server_default=sa.text("'0'"),
            nullable=True,
        ),
    )


def downgrade():
    op.drop_column("odkform", "form_requireslogin")
    op.drop_column("odkform", "form_lock")
