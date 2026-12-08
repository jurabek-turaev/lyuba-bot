"""Messages the candidate receives (HTML). The admin sees exactly these in the previews."""
import re
from datetime import datetime
from html import escape

import database as db
from services import hr_format

HR_SECTION = "hr"  # company_info row of the HR contact (handlers/company.py)
_USERNAME = re.compile(r"(?<![\w/])@([A-Za-z][A-Za-z0-9_]{3,31})\b")


async def load_contact() -> str | None:
    """The admin's "📞 Suhbat uchun kontakt" text (HTML), or None while it is empty."""
    row = await db.get_company_section(HR_SECTION)
    return row[0] if row and row[0] else None


def contact_line(contact: str | None) -> list:
    return [f"📞 Kelganingizda bog'laning: {contact}"] if contact else []


def contact_username(contact: str | None) -> str | None:
    """The first @username in the contact text: it becomes a "✉️ HR'ga yozish" button."""
    found = _USERNAME.search(contact or "")
    return found.group(1) if found else None


async def place_point(app: dict) -> tuple:
    """(lat, lon) of the interview place when it is a location of the catalog, else (None, None)."""
    if app.get("interview_location_id"):
        location = await db.get_location(app["interview_location_id"])
        if location is not None:
            return location[2], location[3]
    return None, None


def map_link(lat: float, lon: float) -> str:
    return f'<a href="https://yandex.uz/maps/?pt={lon},{lat}&amp;z=17&amp;l=map">xaritada ochish</a>'


def _interview_lines(interview_at: str, place: str, lat=None, lon=None, note: str | None = None,
                     contact: str | None = None) -> list:
    moment = datetime.strptime(interview_at, "%Y-%m-%d %H:%M")
    day = hr_format.interview_time(interview_at).rsplit(", ", 1)[0]  # "25-noyabr, seshanba"
    lines = [
        f"📅 Sana: <b>{day}</b>",
        f"🕙 Vaqt: <b>{moment:%H:%M}</b>",
        f"📍 Manzil: <b>{escape(place)}</b>",
    ]
    if lat is not None and lon is not None:
        lines.append(f"🗺 Xaritada: {map_link(lat, lon)}")
    if note:
        lines.append(f"📝 {escape(note)}")
    return lines + contact_line(contact)


def invitation(full_name: str, interview_at: str, place: str, lat=None, lon=None,
               note: str | None = None, moved: bool = False, contact: str | None = None) -> str:
    if moved:
        head = [f"🔁 Hurmatli {escape(full_name)}!", "", "Suhbat vaqti o'zgartirildi. Yangi vaqt:"]
    else:
        head = [f"🎉 Hurmatli {escape(full_name)}!", "",
                "Arizangiz ko'rib chiqildi va Sizni suhbatga taklif qilamiz."]
    return "\n".join(head + [""] + _interview_lines(interview_at, place, lat, lon, note, contact)
                     + ["", "Lyuba jamoasi"])


def reminder(full_name: str, interview_at: str, place: str, lat=None, lon=None, note: str | None = None,
             today: bool = False, contact: str | None = None) -> str:
    when = "bugun" if today else "ertaga"
    return "\n".join([f"⏰ Hurmatli {escape(full_name)}, {when} suhbatingiz bor!", ""]
                     + _interview_lines(interview_at, place, lat, lon, note, contact)
                     + ["", "Sizni kutamiz! Lyuba jamoasi"])


def invited_status(interview_at: str, place: str, lat=None, lon=None, note: str | None = None,
                   contact: str | None = None, now: datetime | None = None) -> str:
    """The answer to anything an invited candidate writes: the interview, not "under review"."""
    now = now or datetime.now()
    moment = datetime.strptime(interview_at, "%Y-%m-%d %H:%M")
    if moment.date() < now.date():
        return "\n".join(["⏳ Suhbat natijasi ko'rib chiqilmoqda. Javob shu yerga keladi."]
                         + ([""] + contact_line(contact) if contact else []))
    head = "📅 Bugun suhbatingiz bor:" if moment.date() == now.date() else "📅 Siz suhbatga taklif qilingansiz:"
    lines = [head, ""] + _interview_lines(interview_at, place, lat, lon, note, contact)
    if moment.date() == now.date():
        lines += ["", "Kelganingizda pastdagi «✅ Suhbatga keldim» tugmasini bosing."]
    return "\n".join(lines)


def rejection(full_name: str, position: str | None) -> str:
    applied = (f"Lyuba kompaniyasidagi {escape(position)} lavozimiga" if position
               else "Lyuba kompaniyasiga")
    return (
        f"Hurmatli {escape(full_name)},\n\n"
        f"{applied} ariza topshirganingiz va jamoamizga qo‘shilishga qiziqish bildirganingiz uchun tashakkur.\n"
        "Arizangizni diqqat bilan ko‘rib chiqqach, ushbu lavozim bo‘yicha hozirgi talablarimizga tajribasi "
        "ko‘proq mos keladigan boshqa nomzodlar bilan jarayonni davom ettirishga qaror qildik.\n"
        "Ariza topshirishga vaqt ajratganingiz uchun minnatdorchilik bildiramiz hamda ish qidirish "
        "jarayonida sizga omad tilaymiz.\n\n"
        "Hurmat bilan,\n"
        "Lyuba jamoasi"
    )


def hired(full_name: str, position: str | None) -> str:
    where = f" <b>{escape(position)}</b> lavozimiga" if position else ""
    return (f"🎉 Tabriklaymiz, {escape(full_name)}!\n\n"
            f"Siz{where} ishga qabul qilindingiz. Jamoamizga xush kelibsiz!\n\n"
            "Ishni boshlash uchun /start bosing.")


def no_show(full_name: str) -> str:
    return (f"Hurmatli {escape(full_name)},\n\n"
            "Belgilangan vaqtda suhbatga kelmaganingiz sababli arizangiz yopildi. "
            "Xohlasangiz, qayta ariza topshirishingiz mumkin: /start ni bosing.\n\n"
            "Lyuba jamoasi")
