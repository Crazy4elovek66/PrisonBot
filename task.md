# ТЕХНИЧЕСКОЕ ЗАДАНИЕ: УСТРАНЕНИЕ ЗАВИСИМОСТИ ОТ `numpy` В `tests/test_ui_theme.py` ДЛЯ ЧИСТОГО ПРОХОЖДЕНИЯ CI

Ты выступаешь в роли Senior Python / QA Automation инженера на проекте PrisonBot.

**Контекст проблемы:**
- На GitHub Actions упал ровно 1 тест из 358: `tests/test_ui_theme.py::test_ui_theme_webp_assets_and_palette` с ошибкой `ModuleNotFoundError: No module named 'numpy'` на строке `153`.
- Все остальные `357` тестов прошли успешно.
- Пакет `numpy` отсутствует в `requirements.txt` и НЕ должен добавляться в зависимости проекта и на VPS ради одной проверки статических картинок.

---

## 1. ЦЕЛЬ И БИЗНЕС-ТРЕБОВАНИЯ

1. **Полностью удалить импорт `numpy` из `tests/test_ui_theme.py`** (и проверить остальные тесты в `tests/`, чтобы там не было других неучтенных зависимостей вне `requirements.txt`).
2. **Сохранить полноценную проверку WebP-ассетов и палитры без лишних пакетов:**
   - обязательная часть теста должна работать на стандартной библиотеке Python + зависимостях из `requirements.txt` (существование файлов `web/static/assets/ui/barbed_wire.webp` и `web/static/assets/ui/stamp_wire.webp`, валидная бинарная сигнатура `RIFF....WEBP`, ненулевой размер, отдача `200 OK` по HTTP, наличие `clamp()` и палитры кнопок в `theme_concrete_copper.css`, регистрация в `index.html` и `sw.js`);
   - попиксельную проверку альфа-канала и монохромности штампа переписать на чистом `Pillow` (`PIL.Image`: `img.getpixel(...)` и `img.getdata()` без `numpy`).
3. **Защитить CI от возможного отсутствия `Pillow` в `requirements.txt`:**
   - проверить `requirements.txt`: если `Pillow` там присутствует - использовать `PIL.Image` напрямую без `numpy`;
   - если `Pillow` отсутствует в `requirements.txt` - не раздувать зависимости сервера без необходимости, а обернуть только попиксельный блок в `try: from PIL import Image except ImportError: Image = None` (при наличии `PIL` локально гоняется полный попиксельный аудит, а в чистом CI без `PIL` гарантированно проверяется бинарный заголовок `RIFF....WEBP`, наличие `VP8X`/`ALPH` чанка прозрачности в WebP, размеры и HTTP `200 OK`).
4. **Железные рамки:**
   - НЕ добавлять `numpy` в `requirements.txt`;
   - НЕ изменять боевой код (`web/*`, `workers/*`, `client/*`, `core/*`) и уже готовые ассеты `web/static/assets/ui/*.webp`;
   - НЕ выполнять ручной деплой на VPS.

---

## 2. КОНФИГУРАЦИЯ

### Затрагиваемые файлы
- `tests/test_ui_theme.py` - переработка `test_ui_theme_webp_assets_and_palette` без `numpy`.
- `requirements.txt` - только чтение (проверка реального списка зависимостей CI).

---

## 3. ЛОГИКА / АРХИТЕКТУРА

### 3.1. Замена `numpy`-проверок на чистый Python + `PIL.Image`
```python
# 1. Всегда (stdlib - работает в любом чистом окружении CI):
raw = asset_path.read_bytes()
assert len(raw) > 512
assert raw[:4] == b"RIFF" and raw == b"WEBP"
# Проверка наличия альфа-канала в WebP (флаг alpha в VP8X или lossless VP8L)
assert (b"ALPH" in raw) or (raw == b"VP8L") or (
    raw == b"VP8X" and len(raw) > 20 and bool(raw[20] & 0x10)
)

# 2. Попиксельный аудит на чистом Pillow (без numpy):
if Image is not None:
    with Image.open(asset_path) as img:
        rgba = img.convert("RGBA")
        w, h = rgba.size
        assert w > 0 and h > 0
        # Прозрачность углов
        for pt in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]:
            assert rgba.getpixel(pt)[3] == 0
        pixels = list(rgba.getdata())
        opaque = [p for p in pixels if p[3] >= 200]
        assert len(opaque) > 0
        # Для stamp_wire.webp - проверка монохромности без рыжего/медного перекоса:
        if is_stamp:
            sample = opaque[::max(1, len(opaque) // 500)]
            assert all(abs(r - b) <= 25 for r, g, b, a in sample)
```

### 3.2. Проверка чистоты импортов в `tests/`
- Просканировать `tests/test_ui_theme.py` (и новые тесты последних коммитов) на предмет любых импортов пакетов, отсутствующих в `requirements.txt` (например, `numpy`, `cv2`, `scipy`).

---

## 4. ТЕСТИРОВАНИЕ

1. Прогнать `python -m pytest tests/test_ui_theme.py -v` в обычном режиме (с `PIL`, если установлен).
2. Смоделировать чистое CI-окружение без `numpy` (и без `PIL`, если его нет в `requirements.txt`) через `-c` с блокировкой импорта в `sys.modules["numpy"] = None`, чтобы на 100% убедиться, что `test_ui_theme_webp_assets_and_palette` проходит без ошибок.
3. Прогнать весь пакет тестов `python -m pytest -q tests/` -> `358 passed, 0 failed`.

---

## 5. ПОРЯДОК РЕАЛИЗАЦИИ ДЛЯ АГЕНТА

### Чеклист выполнения
- [ ] 1. Проверить `requirements.txt` (наличие `Pillow` / отсутствие `numpy`) и прочитать `tests/test_ui_theme.py` вокруг строки `153`.
- [ ] 2. Полностью убрать `import numpy` из `tests/test_ui_theme.py`, переписать проверку `barbed_wire.webp` и `stamp_wire.webp` на чистый stdlib (`RIFF....WEBP` + проверка альфа-флага/чанка) + чистый `PIL.Image` (`getpixel`/`getdata`, с безопасным fallback если `Pillow` нет в `requirements.txt`).
- [ ] 3. Проверить, что в других файлах `tests/` нет случайных импортов `numpy`.
- [ ] 4. Запустить `tests/test_ui_theme.py`, проверить работу теста при заблокированном `numpy` и выполнить полный прогон `python -m pytest -q tests/`.
- [ ] 5. Очистить кэши, проверить `git status` (изменен только `tests/test_ui_theme.py`) и кратко отчитаться о готовности к `git push`.

### Команды проверки
```bash
python -m pytest tests/test_ui_theme.py -v
python -c "import sys, pytest; sys.modules['numpy'] = None; raise SystemExit(pytest.main(['tests/test_ui_theme.py', '-v']))"
python -m pytest -q tests/
git status
```