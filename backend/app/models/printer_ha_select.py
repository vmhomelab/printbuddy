"""Model for Home Assistant select entities bound to a printer."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, Integer, String, false, func, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.core.database import Base

# Width of the last_state column. Home Assistant states are capped at 255
# characters; the poller still truncates before persisting so an oversized
# payload cannot fail a PostgreSQL batch commit.
LAST_STATE_MAX_LENGTH = 255


class PrinterHASelect(Base):
    """A controllable Home Assistant ``select`` or ``input_select`` bound to a printer.

    Kept separate from ``SmartPlug`` (which carries ON/OFF power scheduling,
    auto-off, and energy tracking) and from ``PrinterHASensor`` (which is
    read-only by design with alert rules and print-blocking interlocks).
    """

    __tablename__ = "printer_ha_selects"
    __table_args__ = (Index("uq_printer_ha_selects_printer_entity", "printer_id", "entity_id", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), index=True)

    name: Mapped[str] = mapped_column(String(100))
    entity_id: Mapped[str] = mapped_column(String(255))

    show_on_printer_card: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    show_in_camera_view: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    # Last poll or user selection. Persisted so a restart keeps the control's
    # last known option and list until the first poll finishes.
    last_state: Mapped[str | None] = mapped_column(String(LAST_STATE_MAX_LENGTH), nullable=True)
    last_options: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    last_changed: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_checked: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    printer: Mapped["Printer"] = relationship(back_populates="ha_selects")


from backend.app.models.printer import Printer  # noqa: E402
