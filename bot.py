# -*- coding: utf-8 -*-
"""
Discord-бот «Заказы» для фриланс-исполнителей.

Два потока заказов на одном боте (orders.kind = 'regular' | 'reseller'):
  regular :  заказы-admin  -> панель «➕ Создать заказ»  -> карточка в «заказы»
  reseller:  заказы-reseller-admin -> панель «➕ Создать reseller-заказ» -> карточка в «заказы-reseller»
             тикет реселлера содержит предупреждение «❗️• Заказы в этом канале публикуют сторонние люди…»

Поток:
  админ жмёт «Создать …» -> модалка (название, описание, сумма) -> карточка в канал заказов + карточка в админ-канал
  исполнитель жмёт «Взять» -> приватный тикет (исполнитель + админы), заказ ждёт подтверждения
  админ: «Статус ▾» (Свободен / Взят / Выполнен) или «✅ Выполнен» -> карточка меняет цвет, тикет закрывается
"""
from __future__ import annotations

import asyncio
import json
import logging
import logging.handlers
import os
import re
import secrets
import sys
import urllib.request
from datetime import datetime

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

import orders_core as core
import order_texts as T

BASE_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
DB_PATH = os.path.join(BASE_DIR, "orders.db")

DEFAULT_CONFIG = {
    "token": "",
    "guild_id": 0,
    "admin_channel_id": 0,            # «заказы-admin» (regular)
    "orders_channel_id": 0,           # «заказы» (regular)
    "reseller_admin_channel_id": 0,   # «заказы-reseller-admin»
    "reseller_orders_channel_id": 0,  # «заказы-reseller»
    "tickets_category_id": 0,         # категория для приватных тикетов
    "reseller_tickets_category_id": 0,  # 0 -> та же категория, что и у обычных тикетов
    "admin_role_ids": [],             # роли, которым доступны админ-кнопки и тикеты
    "admin_user_ids": [],             # отдельные пользователи-админы
    "currency": "₽",
    "delete_ticket_on_done": False,
    # --- верификация (Telegram <-> Discord) ---
    "telegram_token": "",               # токен Telegram-бота от @BotFather (или env TELEGRAM_BOT_TOKEN)
    "telegram_admin_ids": [],           # TG user id админов, которые подтверждают/отклоняют заявки
    "telegram_admin_chat_id": 0,        # общий чат/группа для карточек заявок; 0 -> карточки в ЛС каждому админу
    "telegram_ban_chat_id": 0,          # чат/канал, где банить отклонённых в Telegram; 0 -> только бан в боте
    "verified_role_id": 0,              # роль Discord, которая выдаётся после подтверждения
    "verification_code_ttl_minutes": 30,
}

log = logging.getLogger("orders_bot")

# per-kind channel config keys
CFG_KEYS = {
    core.KIND_REGULAR: ("admin_channel_id", "orders_channel_id", "tickets_category_id"),
    core.KIND_RESELLER: ("reseller_admin_channel_id", "reseller_orders_channel_id", "reseller_tickets_category_id"),
}


# --------------------------------------------------------------------------------------
# config / logging
# --------------------------------------------------------------------------------------
def load_config(path: str = CONFIG_PATH) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8-sig") as f:
            user_cfg = json.load(f)
        if isinstance(user_cfg, dict):
            cfg.update(user_cfg)
    # ENV-переопределения (нужны для хостинга: конфиг через переменные окружения)
    for env_name, key in (("DISCORD_GUILD_ID", "guild_id"), ("VERIFIED_ROLE_ID", "verified_role_id")):
        raw = (os.environ.get(env_name) or "").strip()
        if raw:
            try:
                cfg[key] = int(raw)
            except ValueError:
                pass
    return cfg


def save_config(cfg: dict, path: str = CONFIG_PATH) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def setup_logging(level: str = "INFO") -> None:
    log.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)
    try:
        fh = logging.handlers.RotatingFileHandler(os.path.join(BASE_DIR, "bot.log"), maxBytes=2 * 1024 * 1024,
                                                  backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except Exception:
        pass
    # discord.py's own logger -> warnings only (its INFO is very noisy)
    dlog = logging.getLogger("discord")
    dlog.setLevel(logging.WARNING)
    dlog.handlers.clear()
    for h in log.handlers:
        dlog.addHandler(h)


CFG = load_config()
STORE: core.Store | None = None


# --------------------------------------------------------------------------------------
# visual helpers
# --------------------------------------------------------------------------------------
STATUS_COLOR = {
    core.STATUS_OPEN: discord.Color.green(),
    core.STATUS_PENDING: discord.Color.light_grey(),
    core.STATUS_TAKEN: discord.Color.orange(),
    core.STATUS_DONE: discord.Color.red(),
}


def _dt(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None


def kind_of(order: dict) -> str:
    return T.normalize_kind(order.get("kind"))


def order_texts(order: dict) -> dict:
    return T.texts(kind_of(order))


def _ids(value) -> set[int]:
    out = set()
    for x in value or []:
        try:
            out.add(int(x))
        except (TypeError, ValueError):
            pass
    return out


# кэш «user_id -> имя пользователя» (Discord не рендерит <@id> внутри select-опций)
_USER_NAMES: dict[int, str] = {}


def _user_label(user_id: int, name: str | None = None) -> str:
    """Подпись для select-опции: имя пользователя, а не голый ID."""
    n = (name or _USER_NAMES.get(int(user_id)) or "").strip()
    if not n:
        n = f"user {user_id}"
    return n[:100]


async def _remember_user_names(guild: discord.Guild, user_ids) -> None:
    """Кэширует отображаемые имена участников (display_name / name)."""
    for uid in list(user_ids or []):
        uid = int(uid)
        if uid in _USER_NAMES:
            continue
        member = guild.get_member(uid)
        if member is None:
            try:
                member = await guild.fetch_member(uid)
            except Exception:
                member = None
        label = ""
        if member is not None:
            label = (getattr(member, "display_name", None) or getattr(member, "name", None) or "").strip()
        if not label:
            # участник вне кэша сервера (например, вышел) — берём имя через REST
            label = await _fetch_user_name(uid)
        if label:
            _USER_NAMES[uid] = label


async def _fetch_user_name(user_id: int) -> str:
    """Имя пользователя по ID через REST (работает и для участников вне гильдии)."""
    bot_user = getattr(bot, "user", None)
    token = getattr(bot_user, "token", None)
    if not token:
        return ""
    url = f"https://discord.com/api/v10/users/{int(user_id)}"
    headers = {"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (https://example.com, 1.0)"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return ""
    return (data.get("global_name") or data.get("username") or "").strip()


def is_admin(member, cfg: dict | None = None) -> bool:
    cfg = cfg or CFG
    guild = getattr(member, "guild", None)
    if guild is not None:
        if getattr(member, "id", None) == getattr(guild, "owner_id", None):
            return True
        perms = getattr(member, "guild_permissions", None)
        if perms is not None and (perms.administrator or perms.manage_guild):
            return True
    if getattr(member, "id", None) in _ids(cfg.get("admin_user_ids")):
        return True
    role_ids = {getattr(r, "id", None) for r in (getattr(member, "roles", None) or [])}
    return bool(role_ids & _ids(cfg.get("admin_role_ids")))


def ticket_name(order: dict, member) -> str:
    raw = getattr(member, "display_name", None) or getattr(member, "name", None) or "executor"
    base = re.sub(r"[^\w\-]+", "-", str(raw), flags=re.UNICODE).strip("-_").lower()[:24] or "executor"
    prefix = "reseller-" if kind_of(order) == core.KIND_RESELLER else "заказ-"
    return f"{prefix}{order['id']}-{base}"[:100]


# --------------------------------------------------------------------------------------
# embeds
# --------------------------------------------------------------------------------------
def build_public_embed(order: dict, cfg: dict | None = None) -> discord.Embed:
    cfg = cfg or CFG
    t = order_texts(order)
    st = order["status"]
    e = discord.Embed(
        title=t["public_title"].format(id=order["id"], title=order["title"])[:256],
        description=order["description"][:4000],
        color=STATUS_COLOR[st],
    )
    e.add_field(name=t["field_amount"], value=core.format_amount(order["amount"], cfg.get("currency", "₽")), inline=True)
    e.add_field(name=t["field_status"], value=f"{core.STATUS_EMOJI[st]} {core.STATUS_LABEL[st]}", inline=True)
    if order.get("taken_by"):
        e.add_field(name=t["field_executor"], value=f"<@{order['taken_by']}>", inline=True)
    created = _dt(order.get("created_at"))
    if created is not None:
        e.add_field(name=t["field_created"], value=discord.utils.format_dt(created, "f"), inline=True)
    e.set_footer(text=t["public_footer"].format(id=order["id"], status=core.STATUS_LABEL[st]))
    return e


def build_admin_embed(order: dict, cfg: dict | None = None) -> discord.Embed:
    cfg = cfg or CFG
    t = order_texts(order)
    e = build_public_embed(order, cfg)
    ticket = f"<#{order['ticket_channel_id']}>" if order.get("ticket_channel_id") else "—"
    e.add_field(name=t["field_ticket"], value=ticket, inline=True)
    claimants = STORE.claimants(order["id"]) if (STORE is not None and order.get("status") in (core.STATUS_PENDING, core.STATUS_TAKEN)) else []
    if order.get("status") in (core.STATUS_PENDING, core.STATUS_TAKEN) and claimants:
        lines = []
        for c in claimants:
            uid = int(c.get("user_id") or 0)
            cid = c.get("ticket_channel_id")
            mark = "✅ " if (order.get("status") == core.STATUS_TAKEN and uid == int(order.get("taken_by") or 0)) else "• "
            lines.append(f"{mark}<@{uid}> — {f'<#{cid}>' if cid else 'тикет создаётся…'}")
        e.add_field(name=t.get("field_claimants", "👥 Желающие взять"), value="\n".join(lines)[:1024], inline=False)
    e.add_field(name=t["field_manage"], value=t["manage_hint"], inline=False)
    e.set_footer(text=t["admin_footer"].format(id=order["id"]))
    return e


def build_ticket_embed(order: dict, cfg: dict | None = None) -> discord.Embed:
    cfg = cfg or CFG
    t = order_texts(order)
    e = discord.Embed(
        title=t["ticket_title"].format(id=order["id"], title=order["title"])[:256],
        description=order["description"][:4000],
        color=STATUS_COLOR[order["status"]],
    )
    e.add_field(name=t["field_amount"], value=core.format_amount(order["amount"], cfg.get("currency", "₽")), inline=True)
    e.add_field(name=t["field_executor"], value=f"<@{order['taken_by']}>" if order.get("taken_by") else "—", inline=True)
    e.add_field(name=t["field_status"], value=f"{core.STATUS_EMOJI[order['status']]} {core.STATUS_LABEL[order['status']]}", inline=True)
    e.set_footer(text=t["ticket_footer"].format(id=order["id"]))
    return e


def build_panel_embed(kind: str = core.KIND_REGULAR, cfg: dict | None = None) -> discord.Embed:
    cfg = cfg or CFG
    t = T.texts(kind)
    orders_id = cfg.get(CFG_KEYS[T.normalize_kind(kind)][1])
    orders_ch = f"<#{orders_id}>" if orders_id else f"канал «{t['orders_channel_label']}»"
    e = discord.Embed(
        title=t["panel_title"],
        description=t["panel_body"].format(orders_ch=orders_ch, admin_label=t["admin_channel_label"]),
        color=discord.Color.blurple() if T.normalize_kind(kind) == core.KIND_REGULAR else discord.Color.gold(),
    )
    return e


# --------------------------------------------------------------------------------------
# UI: public order card (channel «заказы» / «заказы-reseller»)
# --------------------------------------------------------------------------------------
class TakeButton(discord.ui.Button):
    def __init__(self, order: dict):
        t = order_texts(order)
        st = order["status"]
        if st == core.STATUS_OPEN:
            label, style, disabled = t["take_label"], discord.ButtonStyle.success, False
        elif st == core.STATUS_PENDING:
            # пока админ не подтвердил взятие — кнопка остаётся активной, другие тоже могут взять
            label, style, disabled = t["pending_take_label"], discord.ButtonStyle.success, False
        elif st == core.STATUS_TAKEN:
            label, style, disabled = t["taken_label"], discord.ButtonStyle.primary, True
        else:
            label, style, disabled = t["done_label"], discord.ButtonStyle.danger, True
        super().__init__(label=label, style=style, disabled=disabled, custom_id=f"order:take:{order['id']}", row=0)
        self.order_id = int(order["id"])

    async def callback(self, interaction: discord.Interaction):
        await handle_take(interaction, self.order_id)


def build_public_view(order: dict) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(TakeButton(order))
    return view


# --------------------------------------------------------------------------------------
# UI: admin card (channel «заказы-admin» / «заказы-reseller-admin»)
# --------------------------------------------------------------------------------------
class StatusSelect(discord.ui.Select):
    def __init__(self, order: dict):
        t = order_texts(order)
        st = order["status"]
        options = [
            discord.SelectOption(label=core.STATUS_LABEL[core.STATUS_OPEN], value=core.STATUS_OPEN, emoji=core.STATUS_EMOJI[core.STATUS_OPEN],
                                 description=t["status_opt_open_desc"], default=(st == core.STATUS_OPEN)),
            discord.SelectOption(label=core.STATUS_LABEL[core.STATUS_TAKEN], value=core.STATUS_TAKEN, emoji=core.STATUS_EMOJI[core.STATUS_TAKEN],
                                 description=t["status_opt_taken_desc"], default=(st == core.STATUS_TAKEN)),
            discord.SelectOption(label=core.STATUS_LABEL[core.STATUS_DONE], value=core.STATUS_DONE, emoji=core.STATUS_EMOJI[core.STATUS_DONE],
                                 description=t["status_opt_done_desc"], default=(st == core.STATUS_DONE)),
        ]
        super().__init__(placeholder=t["status_placeholder"].format(status=core.STATUS_LABEL[st]), options=options,
                         custom_id=f"order:status:{order['id']}", row=0, min_values=1, max_values=1)
        self.order_id = int(order["id"])

    async def callback(self, interaction: discord.Interaction):
        await handle_admin_status(interaction, self.order_id, self.values[0])


class DoneButton(discord.ui.Button):
    def __init__(self, order: dict):
        t = order_texts(order)
        super().__init__(label=t["done_button_label"], emoji="✅", style=discord.ButtonStyle.danger,
                         disabled=(order["status"] == core.STATUS_DONE),
                         custom_id=f"order:done:{order['id']}", row=1)
        self.order_id = int(order["id"])

    async def callback(self, interaction: discord.Interaction):
        await handle_admin_status(interaction, self.order_id, core.STATUS_DONE)


class DeleteButton(discord.ui.Button):
    def __init__(self, order: dict):
        t = order_texts(order)
        super().__init__(label=t["delete_button_label"], emoji="🗑", style=discord.ButtonStyle.secondary,
                         custom_id=f"order:delete:{order['id']}", row=1)
        self.order_id = int(order["id"])

    async def callback(self, interaction: discord.Interaction):
        await handle_delete(interaction, self.order_id)


class ClaimantSelect(discord.ui.Select):
    """Админ выбирает, за кем закрепить заказ (из тех, кто нажал «Взять»)."""

    def __init__(self, order: dict, claimants: list[dict], names: dict[int, str] | None = None):
        t = order_texts(order)
        taken_by = int(order.get("taken_by") or 0)
        names = names or {}
        options = []
        for c in claimants[:25]:
            uid = int(c.get("user_id") or 0)
            tid = c.get("ticket_channel_id")
            # Discord не рендерит <@id> в select-опциях — показываем имя пользователя
            label = _user_label(uid, names.get(uid))
            desc = (f"✅ сейчас выбран · тикет #{tid}" if uid == taken_by else (f"тикет #{tid}" if tid else "тикет создаётся…"))[:100]
            options.append(discord.SelectOption(label=label, value=str(uid), description=desc, default=(uid == taken_by)))
        if not options:
            options = [discord.SelectOption(label="Пока никто не нажал «Взять»", value="none", default=True)]
        ph = t.get("claimant_placeholder", "👤 Выбери исполнителя заказа")
        super().__init__(placeholder=ph[:150], options=options, custom_id=f"order:claimant:{order['id']}",
                         row=2, min_values=1, max_values=1, disabled=(not claimants))
        self.order_id = int(order["id"])
        self.claimants = claimants

    async def callback(self, interaction: discord.Interaction):
        if self.values[0] == "none":
            return
        await handle_pick_claimant(interaction, self.order_id, int(self.values[0]))


def build_admin_view(order: dict) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(StatusSelect(order))
    view.add_item(DoneButton(order))
    view.add_item(DeleteButton(order))
    claimants = STORE.claimants(order["id"]) if STORE is not None else []
    if claimants:
        names = {int(c.get("user_id") or 0): _USER_NAMES.get(int(c.get("user_id") or 0)) for c in claimants}
        view.add_item(ClaimantSelect(order, claimants, names))
    return view


# --------------------------------------------------------------------------------------
# UI: admin panels (one per stream: «заказы-admin» and «заказы-reseller-admin»)
# --------------------------------------------------------------------------------------
def _make_modal(kind: str):
    """Modal class bound to a stream: its title, field labels and the order kind it creates."""
    t = T.texts(kind)

    class _OrderModal(discord.ui.Modal, title=t["modal_title"]):
        name = discord.ui.TextInput(label=t["modal_name_label"], placeholder=t["modal_name_ph"], max_length=100)
        description = discord.ui.TextInput(label="Описание", style=discord.TextStyle.paragraph,
                                           placeholder=t["modal_desc_ph"], max_length=1500)
        amount = discord.ui.TextInput(label=t["modal_amount_label"], placeholder="1500", max_length=32)

        async def on_submit(self, interaction: discord.Interaction):
            await create_order_flow(interaction, self.name.value, self.description.value, self.amount.value, kind)

    return _OrderModal


OrderModal = _make_modal(core.KIND_REGULAR)        # kept for the regular /order_new command
ResellerOrderModal = _make_modal(core.KIND_RESELLER)


def _make_new_order_button(kind: str):
    t = T.texts(kind)

    class _NewOrderButton(discord.ui.Button):
        def __init__(self):
            super().__init__(label=t["panel_new_label"], emoji="➕", style=discord.ButtonStyle.success,
                             custom_id=t["panel_custom_id"], row=0)
            self.kind = kind

        async def callback(self, interaction: discord.Interaction):
            if not is_admin(interaction.user):
                return await deny(interaction)
            if not interaction.guild:
                return await deny(interaction)
            modal_cls = ResellerOrderModal if self.kind == core.KIND_RESELLER else OrderModal
            await interaction.response.send_modal(modal_cls())

    return _NewOrderButton


NewOrderButton = _make_new_order_button(core.KIND_REGULAR)
ResellerNewOrderButton = _make_new_order_button(core.KIND_RESELLER)


def build_panel_view(kind: str = core.KIND_REGULAR) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(ResellerNewOrderButton() if T.normalize_kind(kind) == core.KIND_RESELLER else NewOrderButton())
    return view


# --------------------------------------------------------------------------------------
# interaction helpers
# --------------------------------------------------------------------------------------
async def deny(interaction: discord.Interaction):
    msg = T.GENERIC["deny"]
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


async def refresh_order_messages(guild: discord.Guild, order: dict) -> None:
    """Re-render public and admin cards from the current DB state."""
    for ch_key, msg_key, embed_fn, view_fn in (
        ("public_channel_id", "public_message_id", build_public_embed, build_public_view),
        ("admin_channel_id", "admin_message_id", build_admin_embed, build_admin_view),
    ):
        ch_id, msg_id = order.get(ch_key), order.get(msg_key)
        if not ch_id or not msg_id:
            continue
        channel = guild.get_channel(int(ch_id))
        if channel is None:
            continue
        try:
            msg = await channel.fetch_message(int(msg_id))
            await msg.edit(embed=embed_fn(order), view=view_fn(order))
        except discord.NotFound:
            log.warning("Сообщение %s в канале %s не найдено (заказ #%s)", msg_id, ch_id, order["id"])
        except discord.Forbidden:
            log.warning("Нет прав редактировать сообщение %s (заказ #%s)", msg_id, order["id"])
        except Exception as e:
            log.warning("Не удалось обновить карточку заказа #%s: %r", order["id"], e)


def tickets_category_id(kind: str) -> int:
    kind = T.normalize_kind(kind)
    key = CFG_KEYS[kind][2]
    if kind == core.KIND_RESELLER and CFG.get("reseller_tickets_category_id"):
        return int(CFG["reseller_tickets_category_id"])
    if CFG.get(key):
        return int(CFG[key])
    return int(CFG.get("tickets_category_id") or 0)


async def create_ticket(guild: discord.Guild, order: dict, member) -> discord.TextChannel:
    cfg = CFG
    t = order_texts(order)
    cat_id = tickets_category_id(kind_of(order))
    category = guild.get_channel(cat_id) if cat_id else None
    if not isinstance(category, discord.CategoryChannel):
        category = None

    allow_full = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                                             attach_files=True, embed_links=True)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        member: allow_full,
    }
    me = guild.me or guild.get_member(bot.user.id) if bot.user else None
    if me is not None:
        overwrites[me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True,
                                                     manage_channels=True, manage_messages=True, embed_links=True)
    for rid in _ids(cfg.get("admin_role_ids")):
        role = guild.get_role(rid)
        if role is not None:
            overwrites[role] = allow_full
    for uid in _ids(cfg.get("admin_user_ids")):
        if uid == member.id:
            continue
        target = guild.get_member(uid)
        if target is None:
            try:
                target = await guild.fetch_member(uid)
            except Exception:
                target = discord.Object(id=uid)
        overwrites[target] = allow_full

    return await guild.create_text_channel(
        name=ticket_name(order, member),
        category=category,
        overwrites=overwrites,
        topic=t["ticket_topic"].format(id=order["id"], title=order["title"])[:1024],
        reason=t["ticket_reason"].format(id=order["id"], member=member),
    )


async def close_ticket(guild: discord.Guild, order: dict, done: bool = True) -> None:
    tid = order.get("ticket_channel_id")
    if not tid:
        return
    ch = guild.get_channel(int(tid))
    if ch is None:
        return
    if done and CFG.get("delete_ticket_on_done"):
        try:
            await ch.delete(reason=f"Заказ #{order['id']} выполнен")
            return
        except Exception as e:
            log.warning("Не удалось удалить тикет заказа #%s: %r", order["id"], e)
    executor = guild.get_member(int(order["taken_by"])) if order.get("taken_by") else None
    if executor is not None:
        try:
            await ch.set_permissions(executor, send_messages=False)
        except Exception as e:
            log.warning("Не удалось закрыть тикет для исполнителя: %r", e)
    if done:
        try:
            if not ch.name.startswith("✅"):
                await ch.edit(name=("✅-" + ch.name)[:100], reason=f"Заказ #{order['id']} выполнен")
        except Exception as e:
            log.warning("Не удалось переименовать тикет: %r", e)
        try:
            await ch.send(T.GENERIC["ticket_closed_done"])
        except Exception:
            pass
    else:
        try:
            await ch.send(T.GENERIC["ticket_closed_reopen"])
        except Exception:
            pass


# --------------------------------------------------------------------------------------
# flows
# --------------------------------------------------------------------------------------
def _channel_ids(kind: str) -> tuple[int, int]:
    admin_key, orders_key, _ = CFG_KEYS[T.normalize_kind(kind)]
    return int(CFG.get(admin_key) or 0), int(CFG.get(orders_key) or 0)


async def create_order_flow(interaction: discord.Interaction, title: str, description: str, amount_text: str,
                            kind: str = core.KIND_REGULAR):
    """Called from the order modal (regular or reseller)."""
    kind = T.normalize_kind(kind)
    t = T.texts(kind)
    if not is_admin(interaction.user):
        return await deny(interaction)
    guild = interaction.guild
    if guild is None:
        return await deny(interaction)
    try:
        amount = core.parse_amount(amount_text)
    except core.OrderError as e:
        return await interaction.response.send_message(f"❌ {e}", ephemeral=True)

    admin_id, orders_id = _channel_ids(kind)
    orders_ch = guild.get_channel(orders_id) if orders_id else None
    admin_ch = guild.get_channel(admin_id) if admin_id else None
    if orders_ch is None or admin_ch is None:
        return await interaction.response.send_message(
            f"❌ Каналы не настроены ({t['admin_channel_label']} / {t['orders_channel_label']}). "
            "Выполни `/setup` (или пропиши ID в config.json).", ephemeral=True)

    await interaction.response.send_message("⏳ Создаю заказ…", ephemeral=True)
    try:
        order = STORE.create_order(guild.id, title, description, amount, interaction.user.id, kind)
        pub_msg = await orders_ch.send(embed=build_public_embed(order), view=build_public_view(order))
        adm_msg = await admin_ch.send(embed=build_admin_embed(order), view=build_admin_view(order))
        order = STORE.update(order["id"], public_channel_id=orders_ch.id, public_message_id=pub_msg.id,
                             admin_channel_id=admin_ch.id, admin_message_id=adm_msg.id)
        log.info("%s #%s создан (%s, сумма %s) админом %s", kind, order["id"], order["title"], order["amount"], interaction.user)
        await interaction.edit_original_response(content=t["msg_created"].format(id=order["id"], url=pub_msg.jump_url))
    except core.OrderError as e:
        await interaction.edit_original_response(content=f"❌ {e}")
    except Exception as e:
        log.exception("Ошибка создания заказа")
        await interaction.edit_original_response(content=f"❌ Не удалось создать заказ: {e}")


async def handle_take(interaction: discord.Interaction, order_id: int):
    """Executor pressed «Взять» on the public card.
    Пока админ не подтвердил взятие (статус «Ожидает подтверждения»), заказ могут брать и другие исполнители:
    каждый получает свой приватный тикет, а в тикете виден список желающих.
    """
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    member = interaction.user
    order = STORE.get(order_id)
    if order is None:
        return await interaction.followup.send("❌ Заказ не найден", ephemeral=True)
    if order["status"] not in (core.STATUS_OPEN, core.STATUS_PENDING):
        # refresh the card in case it is stale
        await refresh_order_messages(guild, order)
        return await interaction.followup.send(
            f"❌ Этот заказ уже нельзя взять — статус: {core.STATUS_LABEL[order['status']]}", ephemeral=True)

    # атомарный клейм: open -> pending (первый), либо pending -> +1 желающий (другие исполнители)
    try:
        order = STORE.claim_order(order_id, member.id, None)
    except core.OrderError as e:
        return await interaction.followup.send(f"❌ {e}", ephemeral=True)

    # запоминаем отображаемое имя исполнителя (для селекта в админ-карточке)
    _USER_NAMES[int(member.id)] = (getattr(member, "display_name", None) or getattr(member, "name", None) or "").strip() or f"user {member.id}"
    # ticket for this executor (every claimant gets their own private ticket)
    try:
        ticket = await create_ticket(guild, order, member)
    except Exception as e:
        log.exception("Не удалось создать тикет по заказу #%s", order_id)
        # rollback this claim only; keep the order claimable
        try:
            _remove_claimant(order_id, member.id)
        except Exception:
            pass
        await refresh_order_messages(guild, STORE.get(order_id))
        return await interaction.followup.send(
            "❌ Не удалось создать тикет (проверь права бота: Управление каналами/ролями). Попробуй ещё раз.",
            ephemeral=True)

    # store this claimant's ticket id inside the claimants list; primary ticket stays first
    order = _set_claimant_ticket(order_id, member.id, ticket.id)
    await refresh_order_messages(guild, order)

    t = order_texts(order)
    claimers = len(STORE.claimants(order_id))
    ping_roles = " ".join(f"<@&{int(r)}>" for r in (CFG.get("admin_role_ids") or []))
    ping_users = " ".join(f"<@{int(u)}>" for u in (CFG.get("admin_user_ids") or []))
    ping = " ".join(x for x in (ping_roles, ping_users) if x)

    # reseller tickets start with the warning banner (❗️• Заказы в этом канале публикуют сторонние люди …)
    banner = t.get("ticket_banner")
    if banner:
        try:
            await ticket.send(content=banner, allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            log.warning("Не удалось отправить предупреждение в тикет %s: %r", ticket.id, e)

    # в тикете показываем всех, кто уже нажал «Взять» (пока админ не подтвердил)
    others = [int(c["user_id"]) for c in STORE.claimants(order_id) if int(c.get("user_id") or 0) != member.id]
    others_line = ""
    if others:
        others_line = "\n" + t["msg_ticket_others"].format(users=", ".join(f"<@{u}>" for u in others))
    try:
        await ticket.send(
            content=(t["msg_ticket_greeting"].format(member=member.mention, ping=ping).strip() + others_line),
            embed=build_ticket_embed(order),
            allowed_mentions=discord.AllowedMentions(users=True, roles=True),
        )
    except Exception as e:
        log.warning("Не удалось отправить приветствие в тикет: %r", e)

    # первый желающий: уведомляем админов о новом заказе в работе
    if claimers == 1:
        admin_ch = guild.get_channel(int(_channel_ids(kind_of(order))[0] or 0))
        if admin_ch is not None:
            try:
                await admin_ch.send(
                    content=(f"{ping} — 🆕 заказ #{order_id} взял <@{member.id}> (тикет {ticket.mention}). "
                             "Подтверди взятие или подожди других желающих.").strip(),
                    allowed_mentions=discord.AllowedMentions(users=True, roles=True),
                )
            except Exception as e:
                log.warning("Не удалось уведомить админов о взятии заказа #%s: %r", order_id, e)

    log.info("Заказ #%s (%s) взят: %s (тикет %s, желающих %s)",
             order_id, kind_of(order), member, ticket.id, len(STORE.claimants(order_id)))
    claimers = len(STORE.claimants(order_id))
    msg = t["msg_taken_dm"].format(id=order_id, ticket=ticket.mention)
    if claimers > 1:
        msg += "\n" + t.get("msg_taken_extra_note", "👥 Заказ уже берут ещё исполнители: {n}. Пока админ не подтвердил взятие, его можно брать нескольким.").format(n=claimers - 1)
    await interaction.followup.send(msg, ephemeral=True)


def _set_claimant_ticket(order_id: int, user_id: int, channel_id: int) -> dict:
    """Store the ticket channel id for this claimant and make it the primary ticket of the order."""
    order = STORE.get(order_id)
    if order is None:
        raise core.OrderError("Заказ не найден")
    data = STORE.claimants(order_id)
    for c in data:
        if int(c.get("user_id") or 0) == int(user_id):
            c["ticket_channel_id"] = int(channel_id)
            break
    else:
        data.append({"user_id": int(user_id), "ticket_channel_id": int(channel_id), "at": core.now_iso()})
    # primary ticket for the admin card = the first claimant's ticket (or this one if none)
    primary = order.get("ticket_channel_id")
    if not primary or primary == channel_id:
        primary = int(channel_id)
    return STORE.update(order_id, claimants=json.dumps(data, ensure_ascii=False), ticket_channel_id=int(primary))


def _remove_claimant(order_id: int, user_id: int) -> dict:
    order = STORE.get(order_id)
    if order is None:
        raise core.OrderError("Заказ не найден")
    data = [c for c in STORE.claimants(order_id) if int(c.get("user_id") or 0) != int(user_id)]
    if not data:
        return STORE.update(order_id, status=core.STATUS_OPEN, taken_by=None, taken_at=None,
                            ticket_channel_id=None, claimants=None)
    return STORE.update(order_id, claimants=json.dumps(data, ensure_ascii=False))


async def apply_admin_status(guild: discord.Guild, order_id: int, status: str) -> str:
    """Shared by the admin select / «Выполнен» button / slash commands. Returns a human message."""
    order = STORE.get(order_id)
    if order is None:
        raise core.OrderError("Заказ не найден")
    old = order
    claimants = STORE.claimants(order_id)
    order = STORE.set_status(order_id, status)
    await refresh_order_messages(guild, order)
    if status == core.STATUS_DONE:
        await close_ticket(guild, old, done=True)
        await _close_extra_tickets(guild, order_id, old, done=True)
    elif status == core.STATUS_TAKEN:
        # админ подтвердил взятие: все остальные желающие (кроме taken_by) теряют возможность писать в свои тикеты
        await _close_extra_tickets(guild, order_id, old, done=False)
    elif status == core.STATUS_OPEN and old.get("ticket_channel_id"):
        await close_ticket(guild, old, done=False)
        await _close_extra_tickets(guild, order_id, old, done=False)
    log.info("Заказ #%s: статус %s -> %s", order_id, old["status"], status)
    t = order_texts(order)
    msg = t["msg_status_changed"].format(id=order_id, emoji=core.STATUS_EMOJI[status], status=core.STATUS_LABEL[status])
    if status == core.STATUS_TAKEN:
        extras = [int(c["user_id"]) for c in claimants if int(c.get("user_id") or 0) != int(order.get("taken_by") or 0)]
        if extras:
            msg += "\n" + t["msg_others_closed"].format(users=", ".join(f"<@{u}>" for u in extras))
    return msg


async def _close_extra_tickets(guild: discord.Guild, order_id: int, order: dict, done: bool) -> None:
    """Close tickets of extra claimants (everyone who pressed «Взять» while the order was pending)."""
    primary_ticket = order.get("ticket_channel_id")
    primary_user = order.get("taken_by")
    for c in STORE.claimants(order_id):
        uid = int(c.get("user_id") or 0)
        tid = c.get("ticket_channel_id")
        if not tid:
            continue
        if int(tid) == int(primary_ticket or 0) or uid == int(primary_user or 0):
            continue
        ch = guild.get_channel(int(tid))
        if ch is None:
            continue
        try:
            member = guild.get_member(uid)
            if member is not None:
                await ch.set_permissions(member, send_messages=False)
        except Exception as e:
            log.warning("Не удалось закрыть доп. тикет %s: %r", tid, e)
        try:
            await ch.send(T.GENERIC["ticket_closed_done"] if done else T.GENERIC["ticket_extra_closed"])
        except Exception:
            pass
        if done:
            try:
                if not ch.name.startswith("✅"):
                    await ch.edit(name=("✅-" + ch.name)[:100], reason=f"Заказ #{order_id} выполнен")
            except Exception:
                pass


async def handle_admin_status(interaction: discord.Interaction, order_id: int, status: str):
    await interaction.response.defer()
    if not is_admin(interaction.user):
        return await interaction.followup.send(T.GENERIC["deny"], ephemeral=True)
    try:
        msg = await apply_admin_status(interaction.guild, order_id, status)
    except core.OrderError as e:
        return await interaction.followup.send(f"❌ {e}", ephemeral=True)
    await interaction.followup.send(msg, ephemeral=True)


async def apply_pick_claimant(guild: discord.Guild, order_id: int, user_id: int) -> str:
    """Админ выбрал, за кем закреплён заказ: primary taken_by + ticket_channel_id = выбранный желающий.
    Заказ сразу переходит в статус «Взят», тикеты остальных желающих закрываются."""
    order = STORE.get(order_id)
    if order is None:
        raise core.OrderError("Заказ не найден")
    claimants = STORE.claimants(order_id)
    chosen = next((c for c in claimants if int(c.get("user_id") or 0) == int(user_id)), None)
    if chosen is None:
        raise core.OrderError("Этот исполнитель больше не претендует на заказ")
    old = order
    new_claimants = [chosen] + [c for c in claimants if int(c.get("user_id") or 0) != int(user_id)]
    order = STORE.update(order_id, claimants=json.dumps(new_claimants, ensure_ascii=False),
                         taken_by=int(user_id), ticket_channel_id=chosen.get("ticket_channel_id"),
                         taken_at=old.get("taken_at") or core.now_iso())
    order = STORE.set_status(order_id, core.STATUS_TAKEN)
    await refresh_order_messages(guild, order)
    # все остальные желающие (не выбранный) — тикеты закрываются
    await _close_extra_tickets(guild, order_id, order, done=False)
    log.info("Заказ #%s: админ выбрал исполнителя %s (тикет %s)", order_id, user_id, chosen.get("ticket_channel_id"))
    t = order_texts(order)
    msg = t["msg_status_changed"].format(id=order_id, emoji=core.STATUS_EMOJI[core.STATUS_TAKEN], status=core.STATUS_LABEL[core.STATUS_TAKEN])
    msg += f"\n👤 Выбран исполнитель: <@{user_id}>"
    extras = [int(c["user_id"]) for c in claimants if int(c.get("user_id") or 0) != int(user_id)]
    if extras:
        msg += "\n" + t["msg_others_closed"].format(users=", ".join(f"<@{u}>" for u in extras))
    # выбранному — пинг в его тикет, что админ подтвердил его
    tid = chosen.get("ticket_channel_id")
    if tid:
        ch = guild.get_channel(int(tid))
        if ch is not None:
            try:
                await ch.send(
                    content=f"✅ <@{user_id}> — администратор подтвердил, что заказ #{order_id} закреплён за тобой.",
                    allowed_mentions=discord.AllowedMentions(users=True),
                )
            except Exception as e:
                log.warning("Не удалось пингнуть выбранного исполнителя в тикет %s: %r", tid, e)
    return msg


async def handle_pick_claimant(interaction: discord.Interaction, order_id: int, user_id: int):
    await interaction.response.defer()
    if not is_admin(interaction.user):
        return await interaction.followup.send(T.GENERIC["deny"], ephemeral=True)
    try:
        msg = await apply_pick_claimant(interaction.guild, order_id, user_id)
    except core.OrderError as e:
        return await interaction.followup.send(f"❌ {e}", ephemeral=True)
    await interaction.followup.send(msg, ephemeral=True)


async def handle_delete(interaction: discord.Interaction, order_id: int):
    await interaction.response.defer()
    if not is_admin(interaction.user):
        return await interaction.followup.send(T.GENERIC["deny"], ephemeral=True)
    guild = interaction.guild
    order = STORE.get(order_id)
    if order is None:
        return await interaction.followup.send("❌ Заказ не найден", ephemeral=True)
    # delete cards
    for ch_key, msg_key in (("public_channel_id", "public_message_id"), ("admin_channel_id", "admin_message_id")):
        ch_id, msg_id = order.get(ch_key), order.get(msg_key)
        if not ch_id or not msg_id:
            continue
        ch = guild.get_channel(int(ch_id))
        if ch is None:
            continue
        try:
            m = await ch.fetch_message(int(msg_id))
            await m.delete()
        except Exception:
            pass
    if order.get("ticket_channel_id"):
        await close_ticket(guild, order, done=True)
    t = order_texts(order)
    STORE.delete(order_id)
    log.info("Заказ #%s удалён админом %s", order_id, interaction.user)
    await interaction.followup.send(t["msg_deleted"].format(id=order_id), ephemeral=True)


async def ensure_panel(guild: discord.Guild, kind: str = core.KIND_REGULAR) -> discord.Message | None:
    kind = T.normalize_kind(kind)
    admin_id = _channel_ids(kind)[0]
    admin_ch = guild.get_channel(admin_id) if admin_id else None
    if admin_ch is None:
        log.warning("Панель (%s): канал %s не найден на сервере %s", kind, admin_id, guild.id)
        return None
    key = f"panel_message:{guild.id}" if kind == core.KIND_REGULAR else f"panel_message:{guild.id}:{kind}"
    mid = STORE.meta_get(key)
    if mid:
        try:
            msg = await admin_ch.fetch_message(int(mid))
            if msg.author.id == bot.user.id:
                await msg.edit(embed=build_panel_embed(kind), view=build_panel_view(kind))
                return msg
        except Exception as e:
            log.info("Старая панель %s недоступна (%r) — публикую новую в канале %s", mid, e, admin_ch.id)
    msg = await admin_ch.send(embed=build_panel_embed(kind), view=build_panel_view(kind))
    STORE.meta_set(key, str(msg.id))
    log.info("Панель заказов (%s) опубликована: сообщение %s в канале #%s (%s)", kind, msg.id, admin_ch.name, admin_ch.id)
    return msg


def _norm_channel_name(name: str) -> str:
    """'📦・заказы-admin' -> 'заказыadmin', '📦・заказы-reseller⚠️' -> 'заказыreseller' (emoji/separators stripped)."""
    return re.sub(r"[^0-9a-zа-я]+", "", str(name or "").lower().replace("ё", "е"))


def _is_reseller_name(norm: str) -> bool:
    return "reseller" in norm


def _is_admin_channel_name(norm: str) -> bool:
    return (not _is_reseller_name(norm)) and (norm.endswith("заказыadmin") or norm.endswith("adminзаказы"))


def _is_orders_channel_name(norm: str) -> bool:
    return (not _is_reseller_name(norm)) and norm.endswith("заказы")


def _is_reseller_admin_channel_name(norm: str) -> bool:
    return _is_reseller_name(norm) and "admin" in norm


def _is_reseller_orders_channel_name(norm: str) -> bool:
    return _is_reseller_name(norm) and "admin" not in norm


def find_existing_channel(guild: discord.Guild, kind: str):
    """kind: admin | orders | reseller_admin | reseller_orders | tickets_category"""
    if kind == "tickets_category":
        for cat in guild.categories:
            if _norm_channel_name(cat.name) in {"тикеты", "тикет", "tickets", "ticket", "тикетызаказов"}:
                return cat
        return None
    matcher = {
        "admin": _is_admin_channel_name,
        "orders": _is_orders_channel_name,
        "reseller_admin": _is_reseller_admin_channel_name,
        "reseller_orders": _is_reseller_orders_channel_name,
    }[kind]
    for ch in guild.text_channels:
        if matcher(_norm_channel_name(ch.name)):
            return ch
    return None


async def do_setup(guild: discord.Guild):
    """Attach to existing channels (or create them), save IDs to config.json, post both panels."""
    # regular stream
    admin_ch = guild.get_channel(int(CFG["admin_channel_id"])) if CFG.get("admin_channel_id") else None
    if not isinstance(admin_ch, discord.TextChannel):
        admin_ch = find_existing_channel(guild, "admin") or \
            await guild.create_text_channel("заказы-admin", topic=T.TEXTS[core.KIND_REGULAR]["admin_topic"])
    orders_ch = guild.get_channel(int(CFG["orders_channel_id"])) if CFG.get("orders_channel_id") else None
    if not isinstance(orders_ch, discord.TextChannel):
        orders_ch = find_existing_channel(guild, "orders") or \
            await guild.create_text_channel("заказы", topic=T.TEXTS[core.KIND_REGULAR]["orders_topic"])
    category = guild.get_channel(int(CFG["tickets_category_id"])) if CFG.get("tickets_category_id") else None
    if not isinstance(category, discord.CategoryChannel):
        category = find_existing_channel(guild, "tickets_category") or await guild.create_category("Тикеты")

    # reseller stream
    r_admin_ch = guild.get_channel(int(CFG["reseller_admin_channel_id"])) if CFG.get("reseller_admin_channel_id") else None
    if not isinstance(r_admin_ch, discord.TextChannel):
        r_admin_ch = find_existing_channel(guild, "reseller_admin") or \
            await guild.create_text_channel(T.TEXTS[core.KIND_RESELLER]["admin_channel_name"],
                                            topic=T.TEXTS[core.KIND_RESELLER]["admin_topic"])
    r_orders_ch = guild.get_channel(int(CFG["reseller_orders_channel_id"])) if CFG.get("reseller_orders_channel_id") else None
    if not isinstance(r_orders_ch, discord.TextChannel):
        r_orders_ch = find_existing_channel(guild, "reseller_orders") or \
            await guild.create_text_channel(T.TEXTS[core.KIND_RESELLER]["orders_channel_name"],
                                            topic=T.TEXTS[core.KIND_RESELLER]["orders_topic"])
    r_category_id = int(CFG.get("reseller_tickets_category_id") or 0)
    r_category = guild.get_channel(r_category_id) if r_category_id else None
    if not isinstance(r_category, discord.CategoryChannel):
        r_category = category

    CFG.update({
        "guild_id": guild.id,
        "admin_channel_id": admin_ch.id,
        "orders_channel_id": orders_ch.id,
        "tickets_category_id": category.id,
        "reseller_admin_channel_id": r_admin_ch.id,
        "reseller_orders_channel_id": r_orders_ch.id,
        "reseller_tickets_category_id": r_category.id,
    })
    save_config(CFG)
    await ensure_panel(guild, core.KIND_REGULAR)
    await ensure_panel(guild, core.KIND_RESELLER)
    return {
        core.KIND_REGULAR: (admin_ch, orders_ch, category),
        core.KIND_RESELLER: (r_admin_ch, r_orders_ch, r_category),
    }


# --------------------------------------------------------------------------------------
# verification: Telegram-бот + мосты в Discord
# --------------------------------------------------------------------------------------
TG_VERIFIER = None          # telegram_verify.TelegramVerifier | None
_TG_USERNAME: str = ""


def _tg_token() -> str:
    return (os.environ.get("TELEGRAM_BOT_TOKEN") or CFG.get("telegram_token") or "").strip()


async def tg_get_username() -> str:
    """@username Telegram-бота (нужен для диплинка t.me/<bot>?start=verify_<CODE>)."""
    global _TG_USERNAME
    if TG_VERIFIER is not None and getattr(TG_VERIFIER, "username", None):
        return str(TG_VERIFIER.username)
    if _TG_USERNAME:
        return _TG_USERNAME
    env_user = (os.environ.get("TELEGRAM_BOT_USERNAME") or "").strip().lstrip("@")
    if env_user:
        _TG_USERNAME = env_user
        return _TG_USERNAME
    token = _tg_token()
    if not token:
        return ""
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(f"https://api.telegram.org/bot{token}/getMe") as r:
                data = await r.json(content_type=None)
        if data.get("ok"):
            _TG_USERNAME = str(data["result"]["username"])
    except Exception as e:
        log.warning("Не удалось получить username Telegram-бота (getMe): %r", e)
    return _TG_USERNAME


def _verify_secret() -> str:
    """Секрет подписи диплинков; одинаковый на Discord- и Telegram-хосте."""
    return ((os.environ.get("VERIFY_SECRET") or "").strip()
            or (os.environ.get("DISCORD_TOKEN") or CFG.get("token") or "").strip())


async def build_verify_deeplink(guild_id: int | None, user) -> tuple[str, str]:
    """(персональная подписанная ссылка на Telegram-бота, ошибка).

    Токен в ссылке подписан HMAC и содержит Discord ID + время выдачи, поэтому
    Telegram-боту не нужна общая база с Discord-ботом и не нужно вводить ID руками.
    """
    username = await tg_get_username()
    if not username:
        return "", "❌ Telegram-бот не настроен: впиши `telegram_token` в config.json (или env TELEGRAM_BOT_TOKEN / TELEGRAM_BOT_USERNAME)."
    secret = _verify_secret()
    if not secret:
        return "", "❌ Не задан секрет подписи ссылки (VERIFY_SECRET или токен Discord-бота)."
    uid = int(user.id)
    if STORE is not None and STORE.discord_ban_get(uid) is not None:
        return "", "⛔ Твой Discord-аккаунт забанен после отклонённой верификации."
    latest = STORE.verif_latest_for_discord(uid) if STORE is not None else None
    if latest:
        if latest["status"] == "approved":
            return "", f"✅ Ты уже верифицирован (заявка №{latest['id']})."
        if latest["status"] == "pending":
            return "", (f"⏳ Заявка №{latest['id']} уже на рассмотрении. "
                        "Результат придёт в Telegram-бот, куда подавал заявку.")
    ttl = int(CFG.get("verification_code_ttl_minutes") or 30)
    token = core.make_verify_token(uid, secret, ttl * 60)
    link = f"https://t.me/{username}?start={token}"
    log.info("Ссылка верификации выдана Discord-пользователю %s (%s)", uid, getattr(user, "name", "?"))
    return link, ""


async def build_verify_link(guild_id: int | None, user) -> tuple[str, str]:
    """(текст со ссылкой, ошибка) — для /verify: подписанный диплинк на Telegram-бота."""
    link, err = await build_verify_deeplink(guild_id, user)
    if err:
        return "", err
    ttl = int(CFG.get("verification_code_ttl_minutes") or 30)
    text = (
        "🔐 **Верификация**\n"
        f"Открой Telegram-бота и нажми **Start** — заявка уйдёт администратору автоматически.\n{link}\n\n"
        f"Ссылка персональная, действует {ttl} мин."
    )
    return text, ""


def _verification_guild(guild_id) -> discord.Guild | None:
    gid = int(guild_id or CFG.get("guild_id") or 0)
    return bot.get_guild(gid) if gid else None


async def discord_resolve_user(discord_user_id: int) -> dict | None:
    """Данные Discord-аккаунта для карточки заявки: имя и точная дата создания (из snowflake)."""
    uid = int(discord_user_id)
    created = None
    try:
        created = discord.utils.snowflake_time(uid).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        created = None
    member = None
    for g in bot.guilds:
        member = g.get_member(uid)
        if member is not None:
            break
    name = ""
    if member is not None:
        name = (member.display_name or member.name or "").strip()
    if not name:
        try:
            u = bot.get_user(uid) or await bot.fetch_user(uid)
            name = (getattr(u, "global_name", None) or getattr(u, "name", None) or "").strip()
        except discord.NotFound:
            return None
        except Exception as e:
            log.warning("resolve_user(%s): %r", uid, e)
            return None
    if not name:
        name = f"user {uid}"
    return {"id": uid, "name": name, "created_at": created}


async def discord_search_members(query: str) -> list[dict]:
    """Поиск участников сервера по username/нику (REST members/search) — для привязки из Telegram."""
    token = (os.environ.get("DISCORD_TOKEN") or CFG.get("token") or "").strip()
    gid = int(CFG.get("guild_id") or 0)
    if not token or not gid or not query:
        return []
    url = f"https://discord.com/api/v10/guilds/{gid}/members/search"
    headers = {"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (https://example.com, 1.0)"}
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(url, params={"query": str(query)[:100], "limit": 5}, headers=headers) as r:
                if r.status != 200:
                    log.warning("members/search %r -> HTTP %s", query, r.status)
                    return []
                data = await r.json(content_type=None)
    except Exception as e:
        log.warning("members/search %r: %r", query, e)
        return []
    out = []
    for m in data or []:
        u = m.get("user") or {}
        try:
            uid = int(u["id"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({"id": uid, "username": u.get("username") or "",
                    "name": m.get("nick") or u.get("global_name") or u.get("username") or ""})
    return out


async def discord_approve_verification(discord_user_id: int, guild_id: int | None) -> tuple[bool, str]:
    """Подтверждение: выдать verified_role_id. Возвращает (успех, пометка для карточки)."""
    guild = _verification_guild(guild_id)
    if guild is None:
        return False, "сервер Discord не найден (проверь guild_id в config.json)"
    role_id = int(CFG.get("verified_role_id") or 0)
    if not role_id:
        return False, "в config.json не задан verified_role_id"
    role = guild.get_role(role_id)
    if role is None:
        return False, f"роль {role_id} не найдена на сервере"
    uid = int(discord_user_id)
    member = guild.get_member(uid)
    if member is None:
        try:
            member = await guild.fetch_member(uid)
        except discord.NotFound:
            return False, "участник не найден на сервере Discord — пусть зайдёт по инвайту и админ подтвердит ещё раз"
        except Exception as e:
            return False, f"не удалось получить участника: {e}"
    try:
        await member.add_roles(role, reason="Верификация подтверждена в Telegram")
    except discord.Forbidden:
        return False, "у бота нет прав выдать роль (нужно Manage Roles, роль бота — выше выдаваемой)"
    except Exception as e:
        return False, f"не удалось выдать роль: {e}"
    log.info("Верификация: Discord %s получил роль %s", uid, role.name)
    return True, f"Discord: выдана роль «{role.name}»"


async def discord_reject_verification(discord_user_id: int, guild_id: int | None, reason: str) -> tuple[bool, str]:
    """Отклонение: бан в Discord по ID (работает, даже если участник уже вышел с сервера)."""
    uid = int(discord_user_id)
    guild = _verification_guild(guild_id)
    if guild is None:
        return False, "Discord: сервер не найден"
    try:
        await guild.ban(discord.Object(id=uid), reason=reason, delete_message_seconds=0)
    except discord.Forbidden:
        return False, "Discord: нет прав на бан (нужно Ban Members)"
    except discord.HTTPException as e:
        if e.status == 400 and "already" in str(e).lower():
            pass
        else:
            return False, f"Discord: ошибка бана (HTTP {e.status})"
    except Exception as e:
        return False, f"Discord: ошибка бана ({e})"
    if STORE is not None:
        STORE.discord_ban_add(uid, None, reason)
    log.info("Верификация: Discord %s забанен (%s)", uid, reason)
    return True, "Discord: забанен"


class VerificationStartButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="✅ Пройти верификацию", style=discord.ButtonStyle.success,
                         custom_id="verify:start", row=0)

    async def callback(self, interaction: discord.Interaction):
        link, err = await build_verify_deeplink(interaction.guild_id, interaction.user)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="Открыть Telegram", emoji="✈️", style=discord.ButtonStyle.link, url=link))
        await interaction.response.send_message("Нажми кнопку — Telegram-бот сразу создаст заявку.", view=view, ephemeral=True)


class VerificationPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(VerificationStartButton())


def build_verify_panel_embed() -> discord.Embed:
    return discord.Embed(title="✅ Верификация", color=discord.Color.green())


class VerificationHelpButton(discord.ui.Button):
    """Интерактивная кнопка: присылает ephemeral-текст с инструкцией и ссылкой на TG-бота."""

    def __init__(self):
        super().__init__(label="Как это работает?", emoji="❓", style=discord.ButtonStyle.secondary,
                         custom_id="verify:help", row=1)

    async def callback(self, interaction: discord.Interaction):
        username = await tg_get_username()
        view = discord.ui.View(timeout=None)
        if username:
            view.add_item(discord.ui.Button(label="Открыть Telegram-бота", emoji="✈️", style=discord.ButtonStyle.link,
                                            url=f"https://t.me/{username}?start=panel", row=0))
        text = (
            "**Верификация проходит в Telegram-боте**" + (f" — @{username}" if username else "") + "\n"
            "1. Нажми «✅ Пройти верификацию» (или кнопку ниже) — откроется Telegram-бот.\n"
            "2. Отправь ему свой **Discord ID** числом или **@username**.\n"
            "3. Заявка уйдёт администратору: подтвердит — выдадим роль, отклонит — бан.\n"
            "Результат придёт в чат с ботом."
        )
        await interaction.response.send_message(text, view=view if username else None, ephemeral=True)


class VerificationHelpView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(VerificationHelpButton())


def build_verify_panel_view(tg_username: str = "") -> discord.ui.View:
    """Панель: интерактивная кнопка генерирует персональную подписанную ссылку на Telegram-бота."""
    return VerificationPanelView()


# --------------------------------------------------------------------------------------
# bot + slash commands
# --------------------------------------------------------------------------------------
class OrdersBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=discord.Intents.default())
        self._auto_setup_tried = False

    async def setup_hook(self):
        # re-register persistent views so buttons keep working after a restart
        for order in STORE.list_orders():
            self.add_view(build_public_view(order))
            self.add_view(build_admin_view(order))
        self.add_view(build_panel_view(core.KIND_REGULAR))
        self.add_view(build_panel_view(core.KIND_RESELLER))
        self.add_view(VerificationPanelView())
        self.add_view(VerificationHelpView())
        self._start_telegram()
        try:
            if CFG.get("guild_id"):
                g = discord.Object(id=int(CFG["guild_id"]))
                self.tree.copy_global_to(guild=g)
                await self.tree.sync(guild=g)
            else:
                await self.tree.sync()
        except Exception as e:
            log.warning("Не удалось синхронизировать слеш-команды: %r", e)

    def _start_telegram(self) -> None:
        """Запускает Telegram-бота верификации отдельной задачей в общем event loop (long polling)."""
        global TG_VERIFIER
        if (os.environ.get("DISABLE_TELEGRAM") or "").strip().lower() in ("1", "true", "yes", "on"):
            log.info("Telegram-верификация выключена: DISABLE_TELEGRAM=1 (режим Discord-only для хостинга)")
            return
        token = _tg_token()
        if not token:
            log.info("Telegram-верификация выключена: telegram_token не задан в config.json")
            return
        try:
            from telegram_verify import Hooks, TelegramVerifier
        except Exception as e:
            log.error("Не удалось импортировать telegram_verify (установи aiogram: pip install -r requirements.txt): %r", e)
            return
        hooks = Hooks(resolve_user=discord_resolve_user, approve=discord_approve_verification,
                      reject=discord_reject_verification, search_users=discord_search_members)
        TG_VERIFIER = TelegramVerifier(token=token, store=STORE, cfg=CFG, hooks=hooks, log=log)
        self._tg_task = asyncio.create_task(TG_VERIFIER.run(), name="telegram-verifier")

    async def close(self):
        global TG_VERIFIER
        task = getattr(self, "_tg_task", None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except BaseException:
                pass
        if TG_VERIFIER is not None:
            try:
                await TG_VERIFIER.stop()
            except Exception:
                pass
            TG_VERIFIER = None
        await super().close()

    async def on_ready(self):
        log.info("Бот запущен: %s (id %s)", self.user, self.user.id)
        if TG_VERIFIER is not None and TG_VERIFIER.username:
            log.info("Telegram-верификация активна: @%s", TG_VERIFIER.username)
        guilds = list(self.guilds)
        log.info("Серверы: %s", ", ".join(f"{g.name} ({g.id})" for g in guilds) or "нет — пригласи бота на сервер")

        # подтягиваем имена исполнителей по всем заказам с желающими (для селекта в админ-карточке)
        try:
            for order in (STORE.list_orders() if STORE is not None else []):
                cl = STORE.claimants(order["id"])
                if not cl:
                    continue
                for g in guilds:
                    if int(order.get("guild_id") or 0) != int(g.id):
                        continue
                    await _remember_user_names(g, [int(c.get("user_id") or 0) for c in cl])
        except Exception as e:
            log.warning("Не удалось получить имена исполнителей: %r", e)

        # перерисовываем админ-карточки (в селекте теперь видны имена, а не ID)
        try:
            for order in (STORE.list_orders() if STORE is not None else []):
                for g in guilds:
                    if int(order.get("guild_id") or 0) != int(g.id):
                        continue
                    if not order.get("admin_message_id"):
                        continue
                    await refresh_order_messages(g, order)
        except Exception as e:
            log.warning("Не удалось обновить карточки заказов при старте: %r", e)

        if CFG.get("guild_id") and CFG.get("admin_channel_id"):
            guild = self.get_guild(int(CFG["guild_id"]))
            if guild is not None:
                try:
                    await ensure_panel(guild, core.KIND_REGULAR)
                except Exception as e:
                    log.warning("Не удалось обновить панель заказов: %r", e)
                try:
                    await ensure_panel(guild, core.KIND_RESELLER)
                except Exception as e:
                    log.warning("Не удалось обновить панель reseller-заказов: %r", e)
        elif len(guilds) == 1 and not self._auto_setup_tried:
            # первый запуск: бот на одном сервере — сразу цепляемся к готовым каналам (или создаём) и вешаем панели
            self._auto_setup_tried = True
            guild = guilds[0]
            try:
                res = await do_setup(guild)
                log.info("Автонастройка выполнена: %s (%s) -> %s", guild.name, guild.id, res)
                try:
                    self.tree.copy_global_to(guild=discord.Object(id=guild.id))
                    await self.tree.sync(guild=discord.Object(id=guild.id))
                except Exception as e:
                    log.warning("sync команд для сервера %s не удался: %r", guild.id, e)
            except discord.Forbidden:
                log.warning("Автонастройка: у бота нет прав создавать каналы. Дай права Manage Channels/Manage Roles или создай каналы вручную и выполни /setup.")
            except Exception:
                log.exception("Автонастройка не удалась")


bot = OrdersBot()


@bot.tree.command(name="panel", description=T.TEXTS[core.KIND_REGULAR]["cmd_panel_desc"])
@app_commands.guild_only()
@app_commands.choices(kind=[
    app_commands.Choice(name="заказы-admin", value=core.KIND_REGULAR),
    app_commands.Choice(name="заказы-reseller-admin", value=core.KIND_RESELLER),
])
async def panel_cmd(interaction: discord.Interaction, kind: app_commands.Choice[str] | None = None):
    if not is_admin(interaction.user):
        return await deny(interaction)
    k = kind.value if kind else core.KIND_REGULAR
    admin_id = _channel_ids(k)[0]
    if not admin_id:
        return await interaction.response.send_message("❌ Сначала выполни `/setup`", ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    msg = await ensure_panel(interaction.guild, k)
    t = T.texts(k)
    await interaction.followup.send(f"✅ Панель обновлена: {msg.jump_url}" if msg else f"❌ Канал {t['admin_channel_label']} не найден", ephemeral=True)


@bot.tree.command(name="order_new", description=T.TEXTS[core.KIND_REGULAR]["cmd_new_desc"])
@app_commands.guild_only()
@app_commands.choices(kind=[
    app_commands.Choice(name="заказы-admin", value=core.KIND_REGULAR),
    app_commands.Choice(name="заказы-reseller-admin", value=core.KIND_RESELLER),
])
async def order_new_cmd(interaction: discord.Interaction, kind: app_commands.Choice[str] | None = None):
    if not is_admin(interaction.user):
        return await deny(interaction)
    k = kind.value if kind else core.KIND_REGULAR
    admin_id, orders_id = _channel_ids(k)
    if not (orders_id and admin_id):
        return await interaction.response.send_message("❌ Сначала выполни `/setup`", ephemeral=True)
    await interaction.response.send_modal(ResellerOrderModal() if k == core.KIND_RESELLER else OrderModal())


@bot.tree.command(name="order_list", description="Показать список заказов")
@app_commands.guild_only()
@app_commands.describe(status="Фильтр по статусу", kind="Обычные заказы или reseller")
@app_commands.choices(status=[
    app_commands.Choice(name="Свободен", value=core.STATUS_OPEN),
    app_commands.Choice(name="Ожидает подтверждения", value=core.STATUS_PENDING),
    app_commands.Choice(name="Взят", value=core.STATUS_TAKEN),
    app_commands.Choice(name="Выполнен", value=core.STATUS_DONE),
])
@app_commands.choices(kind=[
    app_commands.Choice(name="Все", value="all"),
    app_commands.Choice(name="Обычные", value=core.KIND_REGULAR),
    app_commands.Choice(name="Reseller", value=core.KIND_RESELLER),
])
async def order_list_cmd(interaction: discord.Interaction, status: app_commands.Choice[str] | None = None,
                         kind: app_commands.Choice[str] | None = None):
    k = kind.value if kind else "all"
    orders = STORE.list_orders(interaction.guild_id, status.value if status else None,
                               None if k == "all" else k)
    lines = []
    for o in orders[:25]:
        t = order_texts(o)
        line = f"**#{o['id']}** • {t['word_cap']} • {o['title']} • {core.format_amount(o['amount'], CFG.get('currency', '₽'))} • {core.STATUS_EMOJI[o['status']]} {core.STATUS_LABEL[o['status']]}"
        if o.get("taken_by"):
            line += f" • <@{o['taken_by']}>"
        lines.append(line)
    title = {core.KIND_REGULAR: T.TEXTS[core.KIND_REGULAR]["msg_list_title"],
             core.KIND_RESELLER: T.TEXTS[core.KIND_RESELLER]["msg_list_title"]}.get(k, "📋 Заказы")
    empty = T.TEXTS.get(k, {}).get("msg_list_empty", "Заказов нет")
    embed = discord.Embed(title=title, description="\n".join(lines) or empty, color=discord.Color.blurple())
    if len(orders) > 25:
        embed.set_footer(text=f"Показаны 25 из {len(orders)}")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="order_status", description="Сменить статус заказа (админ)")
@app_commands.guild_only()
@app_commands.describe(order_id="ID заказа", status="Новый статус")
@app_commands.choices(status=[
    app_commands.Choice(name="Свободен", value=core.STATUS_OPEN),
    app_commands.Choice(name="Взят", value=core.STATUS_TAKEN),
    app_commands.Choice(name="Выполнен", value=core.STATUS_DONE),
])
async def order_status_cmd(interaction: discord.Interaction, order_id: int, status: app_commands.Choice[str]):
    if not is_admin(interaction.user):
        return await deny(interaction)
    await interaction.response.defer(ephemeral=True)
    try:
        msg = await apply_admin_status(interaction.guild, order_id, status.value)
    except core.OrderError as e:
        return await interaction.followup.send(f"❌ {e}", ephemeral=True)
    await interaction.followup.send(msg, ephemeral=True)


@bot.tree.command(name="order_delete", description="Удалить заказ (админ)")
@app_commands.guild_only()
@app_commands.describe(order_id="ID заказа")
async def order_delete_cmd(interaction: discord.Interaction, order_id: int):
    if not is_admin(interaction.user):
        return await deny(interaction)
    await interaction.response.defer(ephemeral=True)
    guild = interaction.guild
    order = STORE.get(order_id)
    if order is None:
        return await interaction.followup.send("❌ Заказ не найден", ephemeral=True)
    for ch_key, msg_key in (("public_channel_id", "public_message_id"), ("admin_channel_id", "admin_message_id")):
        ch_id, msg_id = order.get(ch_key), order.get(msg_key)
        if not ch_id or not msg_id:
            continue
        ch = guild.get_channel(int(ch_id))
        if ch is None:
            continue
        try:
            m = await ch.fetch_message(int(msg_id))
            await m.delete()
        except Exception:
            pass
    if order.get("ticket_channel_id"):
        await close_ticket(guild, order, done=True)
    t = order_texts(order)
    STORE.delete(order_id)
    log.info("Заказ #%s удалён админом %s", order_id, interaction.user)
    await interaction.followup.send(t["msg_deleted"].format(id=order_id), ephemeral=True)


@bot.tree.command(name="verify", description="Получить ссылку на Telegram-бота для прохождения верификации")
@app_commands.guild_only()
async def verify_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    text, err = await build_verify_link(interaction.guild_id, interaction.user)
    await interaction.followup.send(err if err else text, ephemeral=True)


@bot.tree.command(name="verify_panel", description="Опубликовать панель верификации с кнопкой в этот канал (админ)")
@app_commands.guild_only()
async def verify_panel_cmd(interaction: discord.Interaction):
    if not is_admin(interaction.user):
        return await deny(interaction)
    # defer сразу: Discord ждёт ответ 3 сек, а получение username/отправка панели могут не успеть
    await interaction.response.defer(ephemeral=True)
    username = await tg_get_username()
    if not username:
        return await interaction.followup.send("❌ Telegram-бот не настроен: проверь `telegram_token` в config.json.", ephemeral=True)
    await interaction.channel.send(embed=build_verify_panel_embed(), view=build_verify_panel_view(username))
    await interaction.followup.send("✅ Панель верификации опубликована.", ephemeral=True)


@bot.tree.command(name="setup", description="Настроить каналы заказов (обычные + reseller), тикеты и панели")
@app_commands.guild_only()
async def setup_cmd(interaction: discord.Interaction):
    member = interaction.user
    perms = getattr(member, "guild_permissions", None)
    if not (is_admin(member) or (perms is not None and perms.manage_channels)):
        return await deny(interaction)
    guild = interaction.guild
    await interaction.response.defer(ephemeral=True)
    try:
        res = await do_setup(guild)
        # instant sync for this guild so commands appear right away
        try:
            bot.tree.copy_global_to(guild=discord.Object(id=guild.id))
            await bot.tree.sync(guild=discord.Object(id=guild.id))
        except Exception as e:
            log.warning("sync after setup failed: %r", e)
        r_admin, r_orders, r_cat = res[core.KIND_RESELLER]
        admin_ch, orders_ch, category = res[core.KIND_REGULAR]
        await interaction.followup.send(
            "✅ Настроено и сохранено в config.json:\n"
            f"• заказы-admin: {admin_ch.mention}\n"
            f"• заказы: {orders_ch.mention}\n"
            f"• заказы-reseller-admin: {r_admin.mention}\n"
            f"• заказы-reseller: {r_orders.mention}\n"
            f"• тикеты: категория «{category.name}»\n\n"
            "Панели «➕ Создать заказ» и «➕ Создать reseller-заказ» уже в своих админ-каналах. "
            "Если хочешь, чтобы админ-кнопки были доступны ролям (а не только админам сервера) — впиши их ID в `admin_role_ids`.",
            ephemeral=True,
        )
    except discord.Forbidden:
        await interaction.followup.send(
            "❌ У бота нет прав создавать каналы. Дай ему права «Управление каналами» и «Управление ролями».", ephemeral=True)
    except Exception as e:
        log.exception("setup failed")
        await interaction.followup.send(f"❌ Ошибка настройки: {e}", ephemeral=True)


# --------------------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------------------
def main() -> int:
    global STORE, CFG
    CFG = load_config()
    setup_logging(os.environ.get("LOG_LEVEL", "INFO"))
    token = (os.environ.get("DISCORD_TOKEN") or CFG.get("token") or "").strip()
    if not token:
        log.error("Не указан токен бота: впиши token в config.json или задай переменную окружения DISCORD_TOKEN")
        return 2
    db_path = (os.environ.get("ORDERS_DB_PATH") or "").strip() or DB_PATH
    STORE = core.Store(db_path)
    try:
        try:
            bot.run(token, log_handler=None)
        except discord.LoginFailure:
            log.error("Discord отклонил токен (LoginFailure): проверь token в config.json — возможно, он скопирован не полностью или сброшен в Developer Portal")
            return 3
        except discord.PrivilegedIntentsRequired:
            log.error("В Developer Portal включены привилегированные интенты, которые бот не запрашивает — выключи Server Members / Message Content Intent у бота")
            return 4
    finally:
        try:
            STORE.close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
