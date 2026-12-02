import sys
from pathlib import Path
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
import pytest_asyncio
from sqlalchemy import select

from core.database import get_engine, init_db, get_session
from core.models import Account, Notification
from core.drop_parser import DropParser


@pytest_asyncio.fixture
async def drop_setup():
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        acc = Account(phone="+79990001122", nickname="DropHero")
        session.add(acc)
        await session.flush()
        acc_id = acc.id
    yield engine, acc_id
    await dispose_test_pg_engine(engine)


def test_parse_boss_claim_rewards_and_tattoo():
    """Проверка парсинга победы над боссом с валютами (Авторитет, Сигареты, Ключи) и сетом тату."""
    raw_payload = {
        "success": True,
        "reward": [
            {"type": "authority", "amount": 1000},
            {"type": "cigarettes", "amount": 500},
        ],
        "keys": 2,
        "soloSetReward": {
            "title": 'Комплект "Биомеханика"',
            "tattoo": "Самопал +1",
            "owned": 7,
            "total": 20,
        },
    }

    parsed = DropParser.parse_boss_claim(raw_payload, boss_name="Воркута", mode="pacansky")

    assert parsed["category"] == "bosses"
    assert "Воркута" in parsed["title"]
    assert "Пацанский" in parsed["title"]

    currencies = {r["label"]: r["amount"] for r in parsed["rewards"]}
    assert currencies.get("Авторитет") == 1000
    assert currencies.get("Папиросы") == 500
    assert currencies.get("Ключи") == 2

    assert len(parsed["drops"]) == 1
    assert parsed["drops"][0]["kind"] == "tattoo"
    assert parsed["drops"][0]["title"] == 'Комплект "Биомеханика"'
    assert "7/20" in parsed["drops"][0]["subtitle"]


def test_parse_prison_work_stash():
    """Проверка парсинга ходки в тюрьме с выпадением нычки."""
    raw_payload = {
        "success": True,
        "rewardCigarettes": 2,
        "rewardAuthority": 1,
        "stash": True,
    }

    parsed = DropParser.parse_prison_work(raw_payload, prison_name="Бутырка", works_count=1)

    assert parsed["category"] == "prisons"
    assert "Бутырка" in parsed["title"]

    currencies = {r["label"]: r["amount"] for r in parsed["rewards"]}
    assert currencies.get("Сигареты") == 2
    assert currencies.get("Авторитет") == 1

    assert any(d["kind"] == "stash" and d["title"] == "Нычка" for d in parsed["drops"])


@pytest.mark.asyncio
async def test_save_notification_in_db(drop_setup):
    """Проверка сохранения уведомления в таблицу notifications с категорией и is_read=False."""
    engine, acc_id = drop_setup

    data = {
        "category": "bosses",
        "title": "Победа над Сизым",
        "subtitle": "Босс повержен",
        "rewards": [{"currency": "authority", "label": "Авторитет", "amount": 500}],
        "drops": [{"kind": "stash", "title": "Нычка", "subtitle": "Выпала нычка"}],
    }

    notif = await DropParser.save_notification(account_id=acc_id, parsed_data=data, db_engine=engine)

    assert notif.id is not None
    assert notif.category == "bosses"
    assert notif.is_read is False

    async with get_session(engine) as session:
        stmt = select(Notification).where(Notification.id == notif.id)
        saved = (await session.execute(stmt)).scalar_one()
        assert saved.title == "Победа над Сизым"
        assert saved.is_read is False
        assert len(saved.rewards) == 1
        assert len(saved.drops) == 1


def test_parse_boss_defeat_and_prison_day_stage_meta():
    """Проверка parse_boss_defeat (HP прогресс) и parse_prison_work с этапом и кликами."""
    defeat = DropParser.parse_boss_defeat(boss_name="Махно", mode="blotnoy", remaining_hp=3200, max_hp=10000)
    assert defeat["category"] == "bosses"
    assert "Махно" in defeat["title"]
    assert defeat["meta_json"]["type"] == "boss_defeat"
    assert defeat["meta_json"]["outcome"] == "defeat"
    assert defeat["meta_json"]["remaining_hp"] == 3200
    assert defeat["meta_json"]["max_hp"] == 10000

    p_work = DropParser.parse_prison_work(
        {"rewardCigarettes": 15, "respect": 20},
        prison_name="Кресты",
        works_count=1,
        is_day=True,
        stage_num=5,
        prison_id=4,
    )
    assert p_work["title"] == "Кресты: День 5"
    assert p_work["subtitle"] == "Кликов: 1"
    assert p_work["meta_json"]["clicks"] == 1
    assert any(r["currency"] == "respect" and r["amount"] == 20 for r in p_work["rewards"])


def test_zero_loss_boss_claim_all_categories_and_prison_stash_no_try_on():
    payload = {
        "bossId": 39,
        "mode": "odin",
        "rewards": {
            "authority": 1500,
            "cigarettes": 800,
            "rubles": 25,
            "keys": 2,
            "bonusChips": 5,
            "collectionDrop": {"itemId": 7, "title": "Компас"},
            "hiddenItems": [{"id": 99, "name": "Телогрейка", "count": 1}],
            "tattoo": {"id": 12, "name": "Перстень", "set": "Блатной"},
            "clothing": {"id": 34, "name": "Кепка"},
            "room": {"id": 54, "name": "Торт Люськи"},
        },
    }
    parsed = DropParser.parse_boss_claim(payload, boss_name="Воркута", mode="odin")
    assert parsed["title"] == "Победа над боссом: Воркута (В одного)"
    kinds = {d["kind"] for d in parsed["drops"]}
    assert {"stash", "stashed_gear", "tattoo", "clothing", "room", "other"}.issubset(kinds)
    lines = "\n".join(DropParser.format_boss_rewards_lines(parsed))
    for expected in ("Авторитет", "Папиросы", "Рубли", "Ключи", "Компас", "Телогрейка", "Перстень", "Кепка", "Торт Люськи", "bonusChips"):
        assert expected in lines

    p_stash = DropParser.parse_prison_work(
        {
            "rewardCigarettes": 28,
            "collectionDrop": {"itemId": 7, "title": "Коллекция «Компас»", "imageUrl": "assets/PrisonV3/collections/4/1/7.webp"},
        },
        prison_name="КРЕСТЫ",
        works_count=1,
        is_day=True,
        stage_num=7,
        prison_id=4,
    )
    assert len(p_stash["drops"]) == 1
    assert p_stash["drops"][0]["kind"] == "stash"
    assert p_stash["drops"][0]["type"] == "stash"


def test_parse_boss_claim_nested_global_reward_and_damage_bonuses():
    """Парсинг реального контракта POST /api/boss/claim (rewards.globalReward, *ByDamage, stashGearReward)."""
    from core.drop_parser import DropParser

    claim_payload = {
        "success": True,
        "status": "claimed",
        "claimId": "01a214b5a76d782f92a508f666130076",
        "rewards": {
            "mode": "pacansky",
            "title": "Палыч",
            "bossId": 9,
            "result": "victory",
            "globalReward": {
                "keys": 1,
                "authority": 25,
                "currencies": [
                    {"type": "sugar", "amount": 25},
                    {"type": "cigarettes", "amount": "150"},
                ],
            },
            "rublesByDamage": 15,
            "authorityByDamage": 10,
            "bonusKeysByDamage": 1,
            "stashGearReward": {"id": 55, "name": "Заточка"},
        },
    }
    parsed = DropParser.parse_boss_claim(claim_payload, boss_name="Палыч", mode="pacansky")
    cur_map = {r["currency"]: r["amount"] for r in parsed["rewards"]}
    assert cur_map["keys"] == 2          # 1 + bonusKeysByDamage 1
    assert cur_map["authority"] == 35     # 25 + authorityByDamage 10
    assert cur_map["sugar"] == 25
    assert cur_map["cigarettes"] == 150
    assert cur_map["rubles"] == 15
    assert any("Заточка" in d["title"] for d in parsed["drops"])
    inline = DropParser.format_boss_rewards_inline(parsed)
    assert "Ключи +2" in inline
    assert "Авторитет +35" in inline
    assert "Сахар +25" in inline
    assert "Папиросы +150" in inline
    assert "Рубли +15" in inline
    assert "получены" not in inline



def test_parse_boss_claim_resolves_tattoo_clothing_room_and_tg_lines():
    """
    DropParser.parse_boss_claim корректно резолвит наколки (по tattooId из cache),
    шмот (clothingId) и хату (camera/room), а также включает их в строки Telegram.
    """
    from core.drop_parser import DropParser

    payload = {
        "success": True,
        "rewards": {
            "cigarettes": 500,
            "authority": 250,
            "tattoos": [{"tattooId": 181}],
            "clothes": [{"clothingId": 73}],
            "camera": {"id": 33, "name": "Уютная"},
        },
    }
    parsed = DropParser.parse_boss_claim(payload, boss_name="Лютый", mode="avtoritetny")
    kinds = {d.get("kind") for d in parsed["drops"]}
    assert {"tattoo", "clothing", "room"}.issubset(kinds)

    tattoo_drop = next(d for d in parsed["drops"] if d["kind"] == "tattoo")
    assert "Гладиатор" in (tattoo_drop.get("set_name") or "") or "Гладиатор" in tattoo_drop["title"]

    room_drop = next(d for d in parsed["drops"] if d["kind"] == "room")
    assert "Уютная" in room_drop["title"]

    lines_text = "\n".join(DropParser.format_boss_rewards_lines(parsed))
    assert "Гладиатор" in lines_text
    assert "Тапки" in lines_text
    assert "Уютная" in lines_text


def test_sprats_not_converted_to_rubles():
    payload = {
        "rewards": {
            "globalReward": {
                "authority": 500,
                "keys": 1,
                "currencies": [
                    {"type": "cigarettes", "amount": 10000},
                    {"type": "Sprats", "amount": 2},
                ],
            }
        }
    }
    parsed = DropParser.parse_boss_claim(payload, boss_name="Бурят", mode="pacansky")
    by_cur = {r["currency"]: r for r in parsed["rewards"]}
    assert "sprats" in by_cur
    assert by_cur["sprats"]["label"] == "Шпроты"
    assert by_cur["sprats"]["amount"] == 2
    assert "rubles" not in by_cur
    lines_text = "\n".join(DropParser.format_boss_rewards_lines(parsed))
    assert "Шпроты: +2" in lines_text
    assert "Рубли" not in lines_text


def test_unknown_currency_preserved_not_rubles():
    payload = {
        "rewards": {
            "currencies": {"mystery_token": 7},
        }
    }
    parsed = DropParser.parse_boss_claim(payload, boss_name="Тест", mode="pacansky")
    by_cur = {r["currency"]: r for r in parsed["rewards"]}
    assert "mystery_token" in by_cur
    assert by_cur["mystery_token"]["amount"] == 7
    assert "rubles" not in by_cur


def test_parse_boss_claim_nested_reward_list_and_diff_dedup():
    # Реальный формат ответа POST /api/boss/claim с Хирурга
    payload = {
        "success": True,
        "status": "claimed",
        "rewards": {
            "mode": "pacansky",
            "title": "Хирург",
            "bossId": 8,
            "result": "victory",
            "reward": [
                {"type": "clothing", "clothingId": 68, "previewUrl": "assets/Clotch/BrushAnim/6/prev_brash6.webp"},
            ],
            "rubles": 100,
        },
    }
    parsed = DropParser.parse_boss_claim(payload, boss_name="Хирург", mode="pacansky")
    cloth_drops = [d for d in parsed["drops"] if d.get("kind") == "clothing"]
    assert len(cloth_drops) == 1
    assert cloth_drops[0]["itemId"] == 68
    assert "Опасный" in (cloth_drops[0].get("setName") or cloth_drops[0].get("title") or "")

    # Inventory Diff с дедупликацией: 68 уже есть, добавляется только 67 и хата 15
    added = DropParser.merge_inventory_diff_drops(parsed, new_clothing_ids=[68, 67], new_tattoo_ids=[], new_camera_ids=[15])
    assert added == 2
    assert len([d for d in parsed["drops"] if d.get("itemId") == 68]) == 1
    assert any(d.get("itemId") == 67 and d.get("kind") == "clothing" for d in parsed["drops"])
    assert any(d.get("itemId") == 15 and d.get("kind") == "room" for d in parsed["drops"])


def test_vyshibala_anti_tautology_and_enrich_drops():
    payload = {
        "success": True,
        "status": "claimed",
        "rewards": {
            "mode": "pacansky",
            "title": "Пресс",
            "bossId": 25,
            "result": "victory",
            "reward": [
                {
                    "type": "clothing",
                    "clothingId": 294,
                    "previewUrl": "assets/Clotch/BrushAnim/31/prev_brash31.webp",
                }
            ],
        },
    }
    parsed = DropParser.parse_boss_claim(payload, boss_name="Пресс", mode="pacansky")
    cloth = [d for d in parsed["drops"] if d.get("kind") == "clothing"][0]
    assert cloth["clothingId"] == 294
    assert cloth["zone"] == 6
    assert cloth["zoneLabel"] == "Рука / Кисть"
    assert cloth["setTotalCount"] == 4
    assert "Вышибала" in cloth["title"]
    assert "Рука / Кисть" in cloth["title"]
    assert "Вышибала — Вышибала" not in cloth["title"]
    assert "—" not in cloth["title"]

    # Обогащение старой записи из БД с тавтологией
    legacy_drop = {
        "kind": "clothing",
        "type": "clothing",
        "id": 294,
        "itemId": 294,
        "set_name": 'Комплект "Вышибала"',
        "setName": 'Комплект "Вышибала"',
        "setId": 'Комплект "Вышибала"',
        "name": "Вышибала",
        "title": 'Комплект "Вышибала" — Вышибала',
        "subtitle": 'Комплект "Вышибала"',
    }
    enriched = DropParser.enrich_drops([legacy_drop], owned_clothing={294})[0]
    assert enriched["title"] == 'Комплект "Вышибала": Рука / Кисть'
    assert enriched["subtitle"] == "Шмот 1/4"
    assert enriched["setOwnedCount"] == 1
    assert enriched["setTotalCount"] == 4
    assert enriched["zone"] == 6


def test_back_tattoo_is_back_zone_and_camera_drop():
    DropParser.load_cosmetic_catalog()
    back_tattoo = next(
        t for t in DropParser._tattoo_by_id.values() if int(t.get("zone") or 0) >= 23
    )
    enriched_tt = DropParser.enrich_drop(
        {"kind": "tattoo", "id": back_tattoo["id"], "itemId": back_tattoo["id"]},
        owned_tattoos={int(back_tattoo["id"])},
    )
    assert enriched_tt["tattooId"] == int(back_tattoo["id"])
    assert enriched_tt["isBackZone"] is True
    assert "Спина" in enriched_tt["zoneLabel"]

    cam = DropParser.enrich_drop({"kind": "room", "id": 15, "itemId": 15}, owned_cameras={15})
    assert cam["kind"] == "room"
    assert cam["cameraId"] == 15
    assert cam["isOwned"] is True


def test_stash_vs_stashed_gear_strict_separation():
    payload = {
        "success": True,
        "status": "claimed",
        "rewards": {
            "mode": "pacansky",
            "title": "Хирург",
            "result": "victory",
            "stashes": [{"itemId": 101, "name": "Шайтан"}],
            "stashedGear": [{"id": 22, "name": "Паяльник", "count": 1}],
        },
    }
    parsed = DropParser.parse_boss_claim(payload, boss_name="Хирург", mode="pacansky")
    stashes = [d for d in parsed["drops"] if d.get("kind") == "stash"]
    gears = [d for d in parsed["drops"] if d.get("kind") == "stashed_gear"]
    assert len(stashes) == 1
    assert stashes[0]["icon"] == "/static/assets/icons/stash.webp"
    assert len(gears) == 1
    assert gears[0]["icon"] == "/static/assets/icons/stashed_gear.webp"
    assert "Паяльник" in gears[0]["title"]


def test_boss_catalog_press_stashed_gear_and_set_progress_stop_when_completed():
    """
    Проверяет:
    1) В каталоге боссов («Пресс») Шуруп/Пропеллер/Лезвие/Паяльник/Тряпка имеют kind=stashed_gear и Заныканный шмот.
    2) Последовательный прогресс комплекта 1/3 -> 2/3 -> 3/3 и 1/34 -> 2/34.
    3) После полной сборки комплекта (owned_before >= total) повторный инкремент не трекается.
    """
    import json
    from pathlib import Path
    from core.drop_parser import SetCatalogIndex

    catalog = json.loads(Path("storage/bosses_catalog.json").read_text(encoding="utf-8"))
    press = next((b for b in catalog if "Пресс" in str(b.get("name") or "")), None)
    assert press is not None
    blotnoy_items = (press.get("modes") or {}).get("blotnoy", {}).get("items") or []
    gear_names = {s.get("name"): s for s in blotnoy_items if s.get("name") in ("Шуруп", "Пропеллер", "Лезвие", "Паяльник", "Тряпка")}
    assert len(gear_names) == 5
    for nm, item in gear_names.items():
        assert item["kind"] == "stashed_gear", f"{nm} must be stashed_gear"
        assert item["bonusText"] == "Заныканный шмот"
        assert "stashed_gear.webp" in item["previewUrl"]

    idx = SetCatalogIndex.get_instance()
    # Находим реальный комплект с total_parts == 3 (или 4) и с >= 10 частями (например, 34)
    small_set = next((s for s in idx.clothing_sets.values() if s["total_parts"] == 3), None)
    if small_set is None:
        small_set = next((s for s in idx.tattoo_sets.values() if s["total_parts"] >= 3), None)
    assert small_set is not None
    ids = sorted(small_set["part_ids"])
    tot = small_set["total_parts"]
    kind = "clothing" if small_set in idx.clothing_sets.values() else "tattoo"

    # Дроп 1 -> 1/tot, Дроп 2 -> 2/tot, Дроп tot -> tot/tot (completed=True)
    for step in range(1, tot + 1):
        before_set = set(ids[: step - 1])
        after_set = set(ids[:step])
        kw = {
            "owned_clothing_ids" if kind == "clothing" else "owned_tattoo_ids": after_set,
            "before_clothing_ids" if kind == "clothing" else "before_tattoo_ids": before_set,
        }
        enriched = DropParser.enrich_drops_with_set_progress([{"kind": kind, "itemId": ids[step - 1]}], **kw)
        assert len(enriched) == 1
        assert enriched[0]["set_progress"] == f"{step}/{tot}"
        assert enriched[0]["set_completed"] is (step == tot)

    # Повторный дроп уже собранного комплекта (owned_before == tot) -> не трекается
    already_kw = {
        "owned_clothing_ids" if kind == "clothing" else "owned_tattoo_ids": set(ids),
        "before_clothing_ids" if kind == "clothing" else "before_tattoo_ids": set(ids),
    }
    suppressed = DropParser.enrich_drops_with_set_progress([{"kind": kind, "itemId": ids[0]}], **already_kw)
    assert suppressed == []
