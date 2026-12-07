"""
Admin: "📢 Ochiq vakansiyalar" (handlers/vacancies.py).

Run:  python -m unittest discover -s tests -t . -v
"""
import database as db
from services import bot_switch
from tests.flow_harness import OWNER, FlowTestCase

CANDIDATE = 7001


class AdminVacancyTests(FlowTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        savdo = await self.department_id("Savdo")
        self.sotuvchi, self.kassir = await db.create_positions(savdo, ["Sotuvchi", "Kassir"])
        (self.qandolatchi,) = await db.create_positions(await self.department_id("Ishlab chiqarish"),
                                                        ["Qandolatchi"])

    async def vacancy_ids(self) -> list:
        return [row[0] for row in await db.list_vacancies()]

    async def test_new_vacancy_at_a_shop_is_opened_with_its_description(self):
        sent = await self.send(OWNER, text="📢 Ochiq vakansiyalar")
        self.assertSent(sent, "Hozircha vakansiya yo'q", "va:new")

        savdo, production = await self.department_id("Savdo"), await self.department_id("Ishlab chiqarish")
        sent = await self.press(OWNER, "va:new")
        self.assertSent(sent, "Qaysi bo'limga", f"va:nd:{savdo}", "Savdo (2)", f"va:nd:{production}",
                        "Lavozimi yo'q bo'limlar: Haydovchi")
        self.assertNotSent(sent, "va:np:")

        sent = await self.press(OWNER, f"va:nd:{savdo}")
        self.assertSent(sent, "Qaysi lavozimga", f"va:np:{self.sotuvchi}", f"va:np:{self.kassir}", "va:new")
        self.assertNotSent(sent, f"va:np:{self.qandolatchi}")

        shop = await self.location_id("Eski bozor")
        sent = await self.press(OWNER, f"va:np:{self.sotuvchi}")
        self.assertSent(sent, "Qaysi ish joyiga", f"va:nl:{self.sotuvchi}:{shop}", f"va:nd:{savdo}")
        self.assertNotSent(sent, "Zavod")
        self.assertEqual(await self.vacancy_ids(), [])

        sent = await self.press(OWNER, f"va:nl:{self.sotuvchi}:{shop}")
        self.assertSent(sent, "Sotuvchi — Eski bozor", "tavsif")
        (vacancy,) = await self.vacancy_ids()
        self.assertFalse((await db.get_vacancy(vacancy))[8], "closed until it has a description")

        sent = await self.send(OWNER, text="Talablar: 18 yoshdan",
                               entities=[{"type": "bold", "offset": 0, "length": 9}])
        self.assertSent(sent, "vakansiya ochildi", "🟢 Ochiq", f"va:o:{vacancy}", "🔴 Yopish")
        row = await db.get_vacancy(vacancy)
        self.assertEqual((row[7], row[8]), ("<b>Talablar:</b> 18 yoshdan", 1))

        # the candidate sees it
        self.assertSent(await self.send(CANDIDATE, text="/start"), f"vc:o:{vacancy}")

        # the same position and shop again: the existing card opens
        sent = await self.press(OWNER, f"va:np:{self.sotuvchi}")
        self.assertSent(sent, "✅ Eski bozor")
        sent = await self.press(OWNER, f"va:nl:{self.sotuvchi}:{shop}")
        self.assertSent(sent, "allaqachon bor", f"va:o:{vacancy}")
        self.assertEqual(len(await self.vacancy_ids()), 1)

    async def test_zavod_is_chosen_automatically(self):
        sent = await self.press(OWNER, f"va:np:{self.qandolatchi}")
        self.assertSent(sent, "Qandolatchi — Zavod", "tavsif")
        self.assertNotSent(sent, "Qaysi ish joyiga")
        (vacancy,) = await self.vacancy_ids()
        self.assertEqual((await db.get_vacancy(vacancy))[6], "Zavod")

    async def test_close_open_preview_and_delete(self):
        vacancy = await self.open_vacancy("Savdo", "Kassir", "Eski bozor", "Ish vaqti: 9-18")

        sent = await self.press(OWNER, f"va:v:{vacancy}")
        self.assertSent(sent, "🟢 Ochiq", "15 belgi", f"va:pv:{vacancy}", f"va:t:{vacancy}")

        sent = await self.press(OWNER, f"va:pv:{vacancy}")
        self.assertSent(sent, "Lavozim: <b>Kassir</b>", "Ish vaqti: 9-18", "Ariza topshirish")

        sent = await self.press(OWNER, f"va:o:{vacancy}")
        self.assertSent(sent, "⚪ Yopiq", "🟢 Ochish")
        self.assertNotSent(await self.send(CANDIDATE, text="/start"), "vc:o:")
        sent = await self.press(OWNER, "va:home")
        self.assertSent(sent, "⚪ Kassir — Eski bozor", "Yopiq: 1 ta")

        await self.press(OWNER, f"va:o:{vacancy}")
        self.assertSent(await self.send(CANDIDATE, text="/start"), f"vc:o:{vacancy}")

        self.assertSent(await self.press(OWNER, f"va:d:{vacancy}"), f"va:dy:{vacancy}")
        sent = await self.press(OWNER, f"va:dy:{vacancy}")
        self.assertSent(sent, "Hozircha vakansiya yo'q")
        self.assertEqual(await self.vacancy_ids(), [])
        self.assertSent(await self.press(OWNER, f"va:v:{vacancy}"), "endi mavjud emas")

    async def test_a_vacancy_without_a_description_cannot_be_opened(self):
        vacancy, _ = await db.create_vacancy(self.sotuvchi, await self.location_id("Eski bozor"))
        self.assertSent(await self.press(OWNER, f"va:o:{vacancy}"), "Avval tavsif yozing")
        self.assertFalse((await db.get_vacancy(vacancy))[8])

        # a switched-off position: the open vacancy is kept but hidden, and says why
        await db.set_vacancy_description(vacancy, "Tavsif")
        await db.set_vacancy_open(vacancy, True)
        await db.set_position_active(self.sotuvchi, False)
        self.assertSent(await self.press(OWNER, f"va:v:{vacancy}"), "⚠️ Ochiq, lekin nomzodlarga ko'rinmaydi")
        self.assertSent(await self.press(OWNER, "va:home"), "⚠️ Sotuvchi — Eski bozor")

    async def test_description_rules(self):
        vacancy = await self.open_vacancy("Savdo", "Sotuvchi", "Eski bozor", "Eski")
        self.assertSent(await self.press(OWNER, f"va:t:{vacancy}"), "tavsifini bitta xabar")
        self.assertSent(await self.send(OWNER, text="x" * 3600), "juda uzun")
        self.assertSent(await self.send(OWNER, photo=[{"file_id": "p", "file_unique_id": "p",
                                                       "width": 1, "height": 1}]), "matn xabari")
        sent = await self.send(OWNER, text="Yangi tavsif")
        self.assertSent(sent, "Tavsif saqlandi")
        self.assertNotSent(sent, "vakansiya ochildi")  # it was open already
        self.assertEqual((await db.get_vacancy(vacancy))[7], "Yangi tavsif")

        # a command cancels the edit and runs as usual
        await self.press(OWNER, f"va:t:{vacancy}")
        self.assertSent(await self.send(OWNER, text="/menu"), "Admin menyusi")
        await self.send(OWNER, text="Bu tavsif emas")
        self.assertEqual((await db.get_vacancy(vacancy))[7], "Yangi tavsif")

    async def test_share_link(self):
        vacancy = await self.open_vacancy("Savdo", "Sotuvchi", "Eski bozor")
        old_link = bot_switch.new_bot_link
        bot_switch.new_bot_link = "https://t.me/lyuba_test_bot"
        self.addCleanup(setattr, bot_switch, "new_bot_link", old_link)
        self.assertSent(await self.press(OWNER, f"va:v:{vacancy}"), f"https://t.me/lyuba_test_bot?start=v{vacancy}")

    async def test_deleting_a_position_or_shop_removes_its_vacancies(self):
        vacancy = await self.open_vacancy("Savdo", "Kassir", "Eski bozor")
        self.assertTrue(await db.delete_position(self.kassir))
        self.assertIsNone(await db.get_vacancy(vacancy))

    async def test_employees_cannot_open_the_admin_screens(self):
        self.assertEqual(self.sent_to(await self.press(CANDIDATE, "va:new"), CANDIDATE), [])
        vacancy, _ = await db.create_vacancy(self.sotuvchi, await self.location_id("Eski bozor"))
        self.assertNotSent(await self.press(CANDIDATE, f"va:dy:{vacancy}"), "O'chirildi")
        self.assertIsNotNone(await db.get_vacancy(vacancy))
