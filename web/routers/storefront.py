"""Публичная скрытая витрина, оферта, политика ПДн и страницы результата оплаты для модерации Robokassa."""

from __future__ import annotations

import html
from pathlib import Path
import re
from typing import Dict, Optional

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse

from core.config import settings
from services.billing import list_public_billing_plans

storefront_router = APIRouter(tags=["storefront"])

_WEB_DIR = Path(__file__).resolve().parent.parent
_TEMPLATES_DIR = _WEB_DIR / "templates" / "storefront"
_CSS_PATH = _WEB_DIR / "static" / "storefront" / "storefront.css"
_FAVICON_PATH = _WEB_DIR / "static" / "favicon.ico"
_LOGO_PATH = _WEB_DIR / "static" / "storefront" / "brand-logo.svg"

_CHECK_SVG = (
    '<svg class="sf-check" width="15" height="15" viewBox="0 0 24 24" fill="none" '
    'stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<polyline points="20 6 9 17 4 12"></polyline></svg>'
)

_SUCCESS_ICON_SVG = (
    '<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
    '<polyline points="20 6 9 17 4 12"></polyline></svg>'
)

_FAIL_ICON_SVG = (
    '<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">'
    '<line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>'
)


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _format_rub(amount: int) -> str:
    return f"{int(amount):,}".replace(",", " ")


def _normalize_telegram_support(raw: object) -> tuple[str, str]:
    handle = str(raw if raw is not None else "").strip().lstrip("@").strip()
    if not handle:
        return "", ""
    return f"https://t.me/{_esc(handle)}", f"@{_esc(handle)}"


def _get_legal_context() -> Dict[str, str]:
    exec_name_raw = str(getattr(settings, "LEGAL_EXECUTOR_NAME", "") or "").strip()
    exec_name = exec_name_raw if exec_name_raw else "Самозанятый (плательщик НПД)"
    inn = str(getattr(settings, "LEGAL_EXECUTOR_INN", "344208863705") or "344208863705").strip()
    phone = str(getattr(settings, "LEGAL_CONTACT_PHONE", "") or "").strip()
    phone_raw = re.sub(r"[^\d+]", "", phone)
    email = str(getattr(settings, "LEGAL_CONTACT_EMAIL", "obwakbot@gmail.com") or "obwakbot@gmail.com").strip()
    tg_url, tg_label = _normalize_telegram_support(getattr(settings, "LEGAL_SUPPORT_TELEGRAM", "@wick_mode"))
    city = str(getattr(settings, "LEGAL_CITY", "") or "").strip()

    phone_footer_html = (
        f'<div>Телефон: <a href="tel:{_esc(phone_raw)}">{_esc(phone)}</a></div>'
        if phone
        else ""
    )
    phone_box_html = (
        f'<div><strong>Телефон:</strong> <a href="tel:{_esc(phone_raw)}">{_esc(phone)}</a></div>'
        if phone
        else ""
    )
    tg_footer_html = (
        f'<div>Поддержка в Telegram: <a href="{tg_url}" target="_blank" rel="noopener noreferrer">{tg_label}</a></div>'
        if tg_url
        else ""
    )
    tg_box_html = (
        f'<div><strong>Поддержка в Telegram:</strong> <a href="{tg_url}" target="_blank" rel="noopener noreferrer">{tg_label}</a></div>'
        if tg_url
        else ""
    )

    city_suffix = f", г. {_esc(city)}" if city else ""
    footer_html = (
        '<footer class="sf-footer">'
        '<div class="sf-container sf-footer-inner">'
        '<div>'
        f'<div><strong>{_esc(exec_name)}</strong></div>'
        f'<div>ИНН: {_esc(inn)}</div>'
        f'{phone_footer_html}'
        f'<div>E-mail: <a href="mailto:{_esc(email)}">{_esc(email)}</a></div>'
        f'{tg_footer_html}'
        '</div>'
        '<div class="sf-footer-links">'
        '<a href="/obwak/offer">Публичная оферта</a>'
        '<a href="/obwak/privacy">Политика конфиденциальности</a>'
        '</div>'
        '</div>'
        '</footer>'
    )
    return {
        "EXECUTOR_NAME": _esc(exec_name),
        "EXECUTOR_INN": _esc(inn),
        "CONTACT_PHONE": _esc(phone),
        "CONTACT_PHONE_RAW": _esc(phone_raw),
        "PHONE_ROW_HTML": phone_box_html,
        "CONTACT_EMAIL": _esc(email),
        "TELEGRAM_URL": tg_url,
        "TELEGRAM_LABEL": tg_label,
        "TELEGRAM_ROW_HTML": tg_box_html,
        "CITY_SUFFIX": city_suffix,
        "FOOTER_HTML": footer_html,
    }


def _build_plans_html() -> str:
    cards = []
    for plan in list_public_billing_plans():
        code = str(plan["code"])
        title = str(plan["title"])
        months = int(plan["months"])
        price_str = _format_rub(int(plan["price_rub"]))
        per_month_str = _format_rub(int(plan["per_month_rub"]))
        savings = int(plan.get("savings_rub") or 0)
        discount = int(plan.get("savings_pct") or 0)
        badge = str(plan.get("badge") or "").strip()
        is_popular = badge == "Популярный"
        card_cls = "sf-plan-card is-popular" if is_popular else "sf-plan-card"
        badge_html = f'<span class="sf-plan-badge">{_esc(badge)}</span>' if badge else ""
        savings_html = (
            f'<div class="sf-plan-savings">Экономия {_esc(_format_rub(savings))} ₽ (-{discount}%)</div>'
            if savings > 0
            else '<div class="sf-plan-savings" style="color:var(--muted);">Базовый тариф</div>'
        )
        cards.append(
            f'<article class="{card_cls}">'
            f'{badge_html}'
            f'<h3 class="sf-plan-title">{_esc(title)}</h3>'
            f'<div class="sf-plan-price">{_esc(price_str)} ₽</div>'
            f'<div class="sf-plan-per-month">{_esc(per_month_str)} ₽/мес</div>'
            f'{savings_html}'
            '<ul class="sf-plan-list">'
            f'<li>{_CHECK_SVG}<span>Полный доступ ко всем функциям на {months} мес.</span></li>'
            f'<li>{_CHECK_SVG}<span>Фоновая автоматизация и уведомления в Telegram</span></li>'
            f'<li>{_CHECK_SVG}<span>1 Telegram-аккаунт = 1 игровой профиль</span></li>'
            f'<li>{_CHECK_SVG}<span>Электронный чек по 422-ФЗ (НПД)</span></li>'
            '</ul>'
            f'<button class="sf-btn {"sf-btn-primary" if is_popular else "sf-btn-secondary"}" '
            f'type="button" data-plan-code="{_esc(code)}" data-plan-title="{_esc(title)}" data-plan-price="{_esc(price_str)}">'
            'Оформить подписку</button>'
            '</article>'
        )
    return "\n".join(cards)


def _render_template(filename: str, context: Dict[str, str]) -> str:
    tpl = (_TEMPLATES_DIR / filename).read_text(encoding="utf-8")
    for key, val in context.items():
        tpl = tpl.replace("{{" + key + "}}", val)
    return tpl


@storefront_router.get("/obwak/assets/storefront.css")
async def get_storefront_css():
    if _CSS_PATH.is_file():
        return FileResponse(
            _CSS_PATH,
            media_type="text/css; charset=utf-8",
            headers={"Cache-Control": "public, max-age=3600"},
        )
    return PlainTextResponse("", status_code=404)


@storefront_router.get("/obwak/assets/favicon.ico")
async def get_storefront_favicon():
    if _FAVICON_PATH.is_file():
        return FileResponse(
            _FAVICON_PATH,
            media_type="image/x-icon",
            headers={"Cache-Control": "public, max-age=86400"},
        )
    return PlainTextResponse("", status_code=404)


@storefront_router.get("/obwak/assets/brand-logo.svg")
async def get_storefront_brand_logo():
    if _LOGO_PATH.is_file():
        return FileResponse(
            _LOGO_PATH,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )
    return PlainTextResponse("", status_code=404)


@storefront_router.get("/obwak", response_class=HTMLResponse)
async def get_storefront_index():
    ctx = _get_legal_context()
    ctx["PLANS_HTML"] = _build_plans_html()
    return HTMLResponse(
        content=_render_template("index.html", ctx),
        headers={"Cache-Control": "no-cache"},
    )


@storefront_router.get("/obwak/offer", response_class=HTMLResponse)
async def get_storefront_offer():
    ctx = _get_legal_context()
    return HTMLResponse(
        content=_render_template("offer.html", ctx),
        headers={"Cache-Control": "no-cache"},
    )


@storefront_router.get("/obwak/privacy", response_class=HTMLResponse)
async def get_storefront_privacy():
    ctx = _get_legal_context()
    return HTMLResponse(
        content=_render_template("privacy.html", ctx),
        headers={"Cache-Control": "no-cache"},
    )


@storefront_router.get("/obwak/billing/success", response_class=HTMLResponse)
async def get_storefront_billing_success(
    InvId: Optional[str] = Query(default=None),
    OutSum: Optional[str] = Query(default=None),
):
    ctx = _get_legal_context()
    details_parts = []
    if InvId:
        details_parts.append(f"<div>Номер заказа: <strong>{_esc(InvId)}</strong></div>")
    if OutSum:
        details_parts.append(f"<div>Сумма: <strong>{_esc(OutSum)} ₽</strong></div>")
    details_html = (
        f'<div class="sf-result-details">{"".join(details_parts)}</div>'
        if details_parts
        else ""
    )
    service_bot_username = str(getattr(settings, "SERVICE_BOT_USERNAME", "") or "").strip().lstrip("@").strip()
    bot_url = f"https://t.me/{_esc(service_bot_username)}" if service_bot_username else "/obwak"
    bot_btn_html = (
        f'<a class="sf-btn sf-btn-primary" href="{bot_url}">Перейти в Telegram-бота</a>'
        if service_bot_username
        else ""
    )
    ctx.update({
        "PAGE_TITLE": "Оплата подтверждена",
        "ICON_CLASS": "is-success",
        "ICON_SVG": _SUCCESS_ICON_SVG,
        "HEADING": "Оплата успешно принята",
        "DESCRIPTION": "Доступ к сервису «Общак Бот» активируется автоматически в течение минуты. Электронный чек сформирован согласно 422-ФЗ.",
        "DETAILS_HTML": details_html,
        "ACTIONS_HTML": (
            f'{bot_btn_html}'
            '<a class="sf-btn sf-btn-secondary" href="/obwak">На главную</a>'
        ),
    })
    return HTMLResponse(
        content=_render_template("payment_result.html", ctx),
        headers={"Cache-Control": "no-cache"},
    )


@storefront_router.get("/obwak/billing/fail", response_class=HTMLResponse)
async def get_storefront_billing_fail(
    InvId: Optional[str] = Query(default=None),
):
    ctx = _get_legal_context()
    details_html = (
        f'<div class="sf-result-details"><div>Номер заказа: <strong>{_esc(InvId)}</strong></div></div>'
        if InvId
        else ""
    )
    tg_btn = (
        f'<a class="sf-btn sf-btn-secondary" href="{ctx["TELEGRAM_URL"]}" target="_blank" rel="noopener noreferrer">'
        f'Поддержка в Telegram ({ctx["TELEGRAM_LABEL"]})</a>'
        if ctx.get("TELEGRAM_URL")
        else ""
    )
    ctx.update({
        "PAGE_TITLE": "Оплата не завершена",
        "ICON_CLASS": "is-fail",
        "ICON_SVG": _FAIL_ICON_SVG,
        "HEADING": "Оплата была отменена или не прошла",
        "DESCRIPTION": "Средства не были списаны. Вы можете вернуться к выбору тарифа или обратиться в поддержку.",
        "DETAILS_HTML": details_html,
        "ACTIONS_HTML": (
            '<a class="sf-btn sf-btn-primary" href="/obwak#plans">Выбрать тариф снова</a>'
            f'<a class="sf-btn sf-btn-secondary" href="mailto:{ctx["CONTACT_EMAIL"]}">Написать на e-mail</a>'
            f'{tg_btn}'
        ),
    })
    return HTMLResponse(
        content=_render_template("payment_result.html", ctx),
        headers={"Cache-Control": "no-cache"},
    )
