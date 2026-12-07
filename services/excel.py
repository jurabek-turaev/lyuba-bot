import calendar
import os
from datetime import date, datetime, timedelta

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import database as db
from services.worktime import hourly_rate, late_hours, shift_hours

TABLES_DIR = "data/tables"
DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"

# Frozen header row and name column, lightly highlighted so they stand out while scrolling
HEADER_FILL = PatternFill("solid", start_color="DDEBF7")
NAME_FILL = PatternFill("solid", start_color="F2F2F2")
LATE_FONT = Font(color="C00000")

# Columns added after "Umumiy soat". They stay empty for employees
# whose schedule has not been set yet.
PAY_HEADER = [
    "Ish grafigi",
    "Kunlik norma (soat)",
    "Oylik norma (soat)",
    "Farq: ortiqcha (soat)",
    "Farq: kechikish (soat)",
    "Belgilangan oylik (so'm)",
    "Soatlik stavka (hisoblangan, so'm)",
    "Ishlagan oylik (so'm)",
]


def _pay_columns(settings, worked_days: list, check_ins: list | None = None) -> list:
    """
    Build the schedule / norms / overtime / lateness / salary cells for one employee.

    settings is (shift_start, shift_end, monthly_salary) or None.
    worked_days is the list of worked hours, one value per day the employee worked.
    check_ins is the first check-in (datetime) of every worked day.

    Every worked day is split into two parts:
    - norm part     = min(hours worked, daily norm)
    - overtime part = max(0, hours worked - daily norm)

    So a day below the norm adds exactly the hours worked to the monthly norm
    (8 h on a 10 h norm gives 8), and monthly norm + overtime = total hours.

    - Monthly norm = sum of the norm parts.
    - Overtime ("Farq: ortiqcha") = sum of the overtime parts, never negative.
    - Lateness ("Farq: kechikish") = hours between the planned start and the first
      check-in of each day, summed and written as a NEGATIVE number (10:30 on a
      09:00 schedule gives -1.5). It is a record for the admin only: it changes
      no other column and is not taken off the earned salary.
    - Fixed monthly salary = the salary the admin entered, shown as is.
    - Hourly rate = (monthly salary / 26) / daily norm.
    - Earned salary = hourly rate * monthly norm. Overtime is NOT paid here:
      the admin sets its price and calculates it by hand.
    """
    if settings is None:
        return [None] * len(PAY_HEADER)

    shift_start, shift_end, monthly_salary = settings
    daily_norm = shift_hours(shift_start, shift_end)
    month_norm = round(sum(min(hours, daily_norm) for hours in worked_days), 2)
    overtime = round(sum(max(0.0, hours - daily_norm) for hours in worked_days), 2)
    late = round(sum(late_hours(check_in, shift_start) for check_in in check_ins or []), 2)
    lateness = -late if late else 0.0

    hourly = earned = None
    if monthly_salary:
        rate = hourly_rate(monthly_salary, daily_norm)
        hourly = round(rate, 2)
        earned = round(rate * month_norm)  # computed from the unrounded rate

    return [
        f"{shift_start}–{shift_end}", daily_norm, month_norm, overtime, lateness,
        monthly_salary, hourly, earned,
    ]


def month_parts(start: date, end: date) -> list[list[date]]:
    """The days of start..end, split by calendar month: one list per month."""
    parts, day = [], start
    while day <= end:
        if not parts or parts[-1][-1].month != day.month:
            parts.append([])
        parts[-1].append(day)
        day += timedelta(days=1)
    return parts


def _collect(rows) -> dict:
    """Attendance rows grouped by employee: name, department, branches, hours and first check-in per day."""
    employees = {}
    for user_id, full_name, username, department, position, branch, work_date, work_hours, check_in_time in rows:
        if user_id not in employees:
            employees[user_id] = {
                "name": full_name,
                "username": username if username else "Mavjud emas",
                "department": department if department else "Aniqlanmagan",
                "position": position if position else "—",
                "branches": [],
                "hours_by_date": {},
                "first_check_in": {},  # date -> earliest check-in of that day
            }
        emp = employees[user_id]
        # A Savdo employee may work in several shops during the month: list them all
        if branch and branch not in emp["branches"]:
            emp["branches"].append(branch)

        day = date.fromisoformat(work_date)
        emp["hours_by_date"][day] = emp["hours_by_date"].get(day, 0.0) + (work_hours or 0.0)
        if check_in_time:
            check_in = datetime.strptime(check_in_time, DATETIME_FORMAT)
            first = emp["first_check_in"].get(day)
            if first is None or check_in < first:
                emp["first_check_in"][day] = check_in
    return employees


def _style_sheet(ws, header: list, name_width: int = 28):
    """Bold wrapped header, frozen header row and name column, both lightly highlighted."""
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        cell.fill = HEADER_FILL
    for i in range(1, len(header) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 14
    ws.column_dimensions["A"].width = name_width  # full names
    ws.freeze_panes = "B2"
    for (cell,) in ws.iter_rows(min_row=2, max_col=1):
        cell.fill = NAME_FILL
        cell.font = Font(bold=True)


def _format_columns(ws, header: list):
    """Lateness in red, thousands separators for money, two decimals for the hourly rate."""
    if "Farq: kechikish (soat)" in header:
        late_column = header.index("Farq: kechikish (soat)") + 1
        for (cell,) in ws.iter_rows(min_row=2, min_col=late_column, max_col=late_column):
            if cell.value:
                cell.font = LATE_FONT
    for title, number_format in (
        ("Belgilangan oylik (so'm)", "#,##0"),
        ("Soatlik stavka (hisoblangan, so'm)", "#,##0.00"),
        ("Ishlagan oylik (so'm)", "#,##0"),
        ("Jami ishlagan oylik (so'm)", "#,##0"),
    ):
        if title in header:
            column = header.index(title) + 1
            for cells in ws.iter_rows(min_row=2, min_col=column, max_col=column):
                cells[0].number_format = number_format


def _month_sheet(ws, employees: dict, days: list, pay_settings: dict) -> dict:
    """
    One month (or a part of it) in the tabel layout:
    Xodim F.I.Sh. | Username | Bo'lim | Lavozim | Filial | <every date> |
    Umumiy ish kuni | Umumiy soat | <schedule, norms, overtime, fixed salary, hourly rate, earned salary>

    Returns {user_id: (worked days, hours, overtime, lateness, earned salary)} for the summary sheet.
    """
    header = (
        ["Xodim F.I.Sh.", "Username", "Bo'lim", "Lavozim", "Filial"]
        + [day.strftime("%d.%m.%Y") for day in days]
        + ["Umumiy ish kuni", "Umumiy soat"]
        + PAY_HEADER
    )
    ws.append(header)

    totals = {}
    for user_id, emp in sorted(employees.items(), key=lambda item: item[1]["name"]):
        row = [emp["name"], emp["username"], emp["department"], emp["position"], ", ".join(emp["branches"])]

        worked_days = []  # rounded hours of every day the employee worked
        check_ins = []    # first check-in of every day the employee worked
        total_hours = 0.0

        for day in days:
            hours = emp["hours_by_date"].get(day)
            if hours:
                rounded = round(hours, 2)
                row.append(rounded)
                worked_days.append(rounded)
                total_hours += rounded
                if day in emp["first_check_in"]:
                    check_ins.append(emp["first_check_in"][day])
            else:
                row.append(None)

        total_hours = round(total_hours, 2)
        pay = _pay_columns(pay_settings.get(user_id), worked_days, check_ins)
        row.append(len(worked_days))
        row.append(total_hours)
        row.extend(pay)
        ws.append(row)
        # pay: schedule, daily norm, month norm, overtime, lateness, fixed, hourly, earned
        totals[user_id] = (len(worked_days), total_hours, pay[3], pay[4], pay[7])

    _style_sheet(ws, header)
    _format_columns(ws, header)
    return totals


def _sheet_title(days: list) -> str:
    """"12.2026" for a whole month, "12.2026 (01–07)" for a part of it."""
    first, last = days[0], days[-1]
    title = first.strftime("%m.%Y")
    whole = first.day == 1 and last.day == calendar.monthrange(last.year, last.month)[1]
    return title if whole else f"{title} ({first.day:02d}–{last.day:02d})"


def _sum(values) -> float | None:
    """Sum of the known values; None when the employee has none (no schedule)."""
    known = [value for value in values if value is not None]
    return round(sum(known), 2) if known else None


def _summary_sheet(ws, employees: dict, titles: list, month_totals: list):
    """One row per employee: days and hours of every month, then the totals of the period."""
    header = ["Xodim F.I.Sh.", "Username", "Bo'lim", "Lavozim"]
    for title in titles:
        header += [f"{title}: ish kuni", f"{title}: soat"]
    header += ["Jami ish kuni", "Jami soat", "Jami ortiqcha (soat)", "Jami kechikish (soat)",
               "Jami ishlagan oylik (so'm)"]
    ws.append(header)

    for user_id, emp in sorted(employees.items(), key=lambda item: item[1]["name"]):
        row = [emp["name"], emp["username"], emp["department"], emp["position"]]
        per_month = [totals.get(user_id, (0, 0.0, None, None, None)) for totals in month_totals]
        for days, hours, *_ in per_month:
            row += [days, hours]
        earned = _sum(item[4] for item in per_month)
        row += [
            sum(item[0] for item in per_month),
            round(sum(item[1] for item in per_month), 2),
            _sum(item[2] for item in per_month),
            _sum(item[3] for item in per_month),
            round(earned) if earned is not None else None,
        ]
        ws.append(row)

    _style_sheet(ws, header)
    late_column = header.index("Jami kechikish (soat)") + 1
    for (cell,) in ws.iter_rows(min_row=2, min_col=late_column, max_col=late_column):
        if cell.value:
            cell.font = LATE_FONT
    _format_columns(ws, header)


async def build_tabel(days_by_month: list[list[date]], file_name: str) -> str:
    """
    A tabel workbook: one sheet per month (part); with several months a "Umumiy"
    (summary) sheet comes first. Returns the path of the created .xlsx file.

    Bo'lim and Lavozim are the employee's current ones, and so are the schedule and
    salary used for the pay columns (their history is not stored). Filial lists where
    the employee checked in during that month.
    """
    first, last = days_by_month[0][0], days_by_month[-1][-1]
    rows = await db.get_attendance_between(first, last)
    pay_settings = await db.get_pay_settings()

    by_month = {}
    for row in rows:
        by_month.setdefault(row[6][:7], []).append(row)  # work_date "YYYY-MM-DD"

    wb = Workbook()
    wb.remove(wb.active)
    titles, month_totals = [], []
    for days in days_by_month:
        title = _sheet_title(days)
        employees = _collect(by_month.get(days[0].strftime("%Y-%m"), []))
        month_totals.append(_month_sheet(wb.create_sheet(title), employees, days, pay_settings))
        titles.append(title)

    if len(days_by_month) > 1:
        _summary_sheet(wb.create_sheet("Umumiy", 0), _collect(rows), titles, month_totals)
        wb.active = 0

    os.makedirs(TABLES_DIR, exist_ok=True)
    file_path = os.path.join(TABLES_DIR, file_name)
    wb.save(file_path)
    return file_path


async def generate_monthly_tabel(year: int, month: int) -> str:
    """
    The tabel of one whole month (every date of the month is a column, also the days
    still to come). All departments are in one sheet, told apart by the "Bo'lim" column.
    Returns the path of the created .xlsx file.
    """
    days_in_month = calendar.monthrange(year, month)[1]
    days = [date(year, month, d) for d in range(1, days_in_month + 1)]
    return await build_tabel([days], f"Tabel_{month:02d}-{year}.xlsx")


async def generate_period_tabel(start: date, end: date) -> str:
    """The tabel of start..end: one sheet per month part, plus "Umumiy" for several months."""
    name = f"Tabel_{start.strftime('%d.%m.%Y')}-{end.strftime('%d.%m.%Y')}.xlsx"
    return await build_tabel(month_parts(start, end), name)
