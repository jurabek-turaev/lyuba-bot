"""
Vacancies: a position wanted at one work place ("Sotuvchi — Eski bozor").

A vacancy is shown to candidates ("open for candidates") when:
- the admin opened it and wrote a description;
- its position, department and work place are active;
- the work place is still where the department works (its Savdo shop, or Zavod
  for a department without shops) — see services/placement.department_locations.
Otherwise it stays in the admin's list, so it can be fixed or opened again.
"""
from dataclasses import dataclass
from html import escape

import database as db
from services import bot_switch, placement

DESCRIPTION_LIMIT = 3500  # a Telegram message holds 4096 characters; the header takes the rest


@dataclass(frozen=True)
class Vacancy:
    id: int
    position_id: int
    position: str
    department_id: int
    department: str
    location_id: int
    location: str
    description: str | None
    is_open: bool
    active: bool  # position, department and work place are active

    @property
    def label(self) -> str:
        return f"{self.position} — {self.location}"


def _vacancy(row) -> Vacancy:
    (vacancy_id, position_id, position, department_id, department, location_id, location,
     description, is_open, active) = row
    return Vacancy(vacancy_id, position_id, position, department_id, department, location_id, location,
                   description, bool(is_open), bool(active))


async def get(vacancy_id: int | None) -> Vacancy | None:
    """Any vacancy by id (open or not), or None."""
    if vacancy_id is None:
        return None
    row = await db.get_vacancy(vacancy_id)
    return _vacancy(row) if row else None


async def list_all() -> list[Vacancy]:
    return [_vacancy(row) for row in await db.list_vacancies()]


async def works_there(vacancy: Vacancy) -> bool:
    """The vacancy's position and work place are active and the department still works there."""
    if not vacancy.active:
        return False
    return vacancy.location_id in {loc.id for loc in await placement.department_locations(vacancy.department_id)}


async def is_visible(vacancy: Vacancy) -> bool:
    """Candidates see it: opened, described and usable."""
    return vacancy.is_open and bool(vacancy.description) and await works_there(vacancy)


async def list_open() -> list[Vacancy]:
    return [vacancy for vacancy in await list_all() if await is_visible(vacancy)]


async def get_open(vacancy_id: int | None) -> Vacancy | None:
    vacancy = await get(vacancy_id)
    return vacancy if vacancy and await is_visible(vacancy) else None


def candidate_card(vacancy: Vacancy) -> str:
    """What candidates read: department, position, work place and the admin's description (HTML)."""
    text = (f"🏢 Bo'lim: <b>{escape(vacancy.department)}</b>\n"
            f"💼 Lavozim: <b>{escape(vacancy.position)}</b>\n"
            f"📍 Ish joyi: <b>{escape(vacancy.location)}</b>")
    if vacancy.description:
        text += "\n\n" + vacancy.description
    return text


def share_link(vacancy_id: int) -> str | None:
    """t.me link that opens the vacancy in the bot (None before the bot knows its username)."""
    return f"{bot_switch.new_bot_link}?start=v{vacancy_id}" if bot_switch.new_bot_link else None


def deep_link_id(args: str | None) -> int | None:
    """"/start v12" -> 12."""
    if args and args.startswith("v") and args[1:].isdigit():
        return int(args[1:])
    return None
