import asyncio
import base64
import datetime
import mimetypes
import os
import uuid
import flet as ft

from services import (
    LocalDB,
    cloud_delete_caja,
    cloud_delete_mov,
    cloud_ping,
    cloud_pull,
    cloud_set_initial,
    cloud_upsert_mov,
    fetch_ve_rates,
    format_copy_bs,
    get_receipts_dir,
    parse_number,
)


def get_palette(is_dark: bool) -> dict:
    if is_dark:
        return {
            "bg": "#0F172A",
            "card": "#1E293B",
            "card_alt": "#263349",
            "border": "#334155",
            "text": "#F8FAFC",
            "subtext": "#94A3B8",
            "primary": "#38BDF8",
            "green_bg": "#064E3B",
            "green_border": "#10B981",
            "green_text": "#6EE7B7",
            "amber_bg": "#451A03",
            "amber_border": "#F59E0B",
            "amber_text": "#FCD34D",
            "red_bg": "#450A0A",
            "red_text": "#FCA5A5",
            "teal_bg": "#042F2E",
            "teal_text": "#5EEAD4",
        }
    return {
        "bg": "#F1F5F9",
        "card": "#FFFFFF",
        "card_alt": "#F8FAFC",
        "border": "#CBD5E1",
        "text": "#0F172A",
        "subtext": "#475569",
        "primary": "#0284C7",
        "green_bg": "#ECFDF5",
        "green_border": "#10B981",
        "green_text": "#047857",
        "amber_bg": "#FFFBEB",
        "amber_border": "#F59E0B",
        "amber_text": "#B45309",
        "red_bg": "#FEF2F2",
        "red_text": "#B91C1C",
        "teal_bg": "#F0FDFA",
        "teal_text": "#0F766E",
    }


def main(page: ft.Page):
    db = LocalDB()
    page.title = "Ahorros USD"
    page.padding = 0

    file_picker = ft.FilePicker()
    page.services.append(file_picker)

    state = {
        "tab": 0,
        "filter": "Todos",
        "search": "",
        "is_dark": db.get_setting("theme_mode", "dark") == "dark",
        "bcv": float(db.get_setting("last_bcv", "0") or 0),
        "paralelo": float(db.get_setting("last_paralelo", "0") or 0),
        "busy": False,
        "receipt_bytes": None,
        "receipt_name": "",
        "receipt_mime": "image/jpeg",
    }

    def apply_theme():
        page.theme_mode = ft.ThemeMode.DARK if state["is_dark"] else ft.ThemeMode.LIGHT
        pal = get_palette(state["is_dark"])
        page.bgcolor = pal["bg"]
        if page.navigation_bar:
            page.navigation_bar.bgcolor = pal["card"]

    def toast(msg: str):
        page.show_dialog(ft.SnackBar(content=ft.Text(msg)))

    def is_cloud_active() -> bool:
        return (
            db.get_setting("cloud_enabled", "0") == "1"
            and bool(db.get_setting("cloud_url", "").strip())
        )

    def compute_savings(cajas: list[dict]) -> dict:
        saldo_ini = parse_number(db.get_setting("saldo_inicial_usd", "0"))
        fisico_in = 0.0
        fisico_out = 0.0
        por_cobrar_usd = 0.0
        por_pagar_usd = 0.0
        pendientes_count = 0
        cerradas_count = 0

        for c in cajas:
            if c["estatus"] == "Pendiente":
                pendientes_count += 1
            else:
                cerradas_count += 1
            if c["tipo"] == "Entrada":
                fisico_in += c["total_abono_fisico"]
                por_cobrar_usd += c["faltante"]
            else:
                fisico_out += c["total_abono_fisico"]
                por_pagar_usd += c["faltante"]

        saldo_fisico = round(saldo_ini + fisico_in - fisico_out, 2)
        return {
            "saldo_ini": round(saldo_ini, 2),
            "saldo_fisico": saldo_fisico,
            "fisico_in": round(fisico_in, 2),
            "fisico_out": round(fisico_out, 2),
            "por_cobrar_usd": round(por_cobrar_usd, 2),
            "por_pagar_usd": round(por_pagar_usd, 2),
            "pendientes_count": pendientes_count,
            "cerradas_count": cerradas_count,
        }

    # --- Controles del formulario Nueva Caja ---
    f_tipo = ft.Dropdown(
        label="Tipo",
        value="Entrada",
        options=[
            ft.DropdownOption(key="Entrada", text="Me deben / Por cobrar (+)"),
            ft.DropdownOption(key="Salida", text="Debo pagar / Gasto (-)"),
        ],
    )
    f_titulo = ft.TextField(
        label="Persona o título",
        hint_text="Ej: Ana, Juan, Pago Internet",
    )
    f_detalle = ft.TextField(
        label="Nota (opcional)",
        hint_text="Ej: Le presté $100 en Bs, le compró a una amiga...",
        multiline=True,
        min_lines=2,
        max_lines=3,
    )
    f_fecha_compra = ft.TextField(
        label="Fecha de compra / registro",
        value=datetime.date.today().strftime("%Y-%m-%d"),
        expand=True,
    )
    f_moneda_deuda = ft.Dropdown(
        label="Moneda del registro",
        value="USD",
        options=[
            ft.DropdownOption(key="USD", text="Dólares directos (USD $)"),
            ft.DropdownOption(key="USD_EN_BS", text="Dólares en Bolívares (pones $ + tasa -> Bs.)"),
            ft.DropdownOption(key="VES", text="Bolívares a Dólares (pones Bs. + tasa -> $)"),
        ],
    )
    f_monto = ft.TextField(
        label="Monto en USD ($)",
        hint_text="Ej: 100 o 4500,50",
        keyboard_type=ft.KeyboardType.NUMBER,
    )
    f_fuente_tasa = ft.Dropdown(
        label="Tasa",
        value="BCV",
        options=[
            ft.DropdownOption(key="BCV", text="Tasa BCV"),
            ft.DropdownOption(key="Paralelo", text="Paralelo / USDT"),
            ft.DropdownOption(key="Manual", text="Tasa escrita (Manual)"),
        ],
    )
    f_tasa = ft.TextField(
        label="Tasa (Bs por 1$)",
        keyboard_type=ft.KeyboardType.NUMBER,
        expand=True,
    )
    f_rate_box = ft.Column(spacing=8, visible=False)
    f_equiv_text = ft.Text("Monto en caja: $0.00 USD", weight=ft.FontWeight.BOLD, size=14)
    f_copy_bs_btn = ft.OutlinedButton(
        content="Copiar Bs limpio",
        icon=ft.Icons.COPY,
        visible=False,
    )

    f_estatus_inicial = ft.Dropdown(
        label="¿Cómo inicia?",
        value="Pendiente",
        options=[
            ft.DropdownOption(key="Pendiente", text="Pendiente (por entregar / pagar)"),
            ft.DropdownOption(key="Cerrado_Fisico", text="Entregado / Pagado hoy en USD Físico"),
            ft.DropdownOption(key="Cerrado_Bs", text="Pagado hoy en Bs. (No afecta ahorro físico)"),
        ],
    )
    f_fecha_entrega = ft.TextField(
        label="Fecha de entrega (si ya cerró)",
        value="",
        hint_text="AAAA-MM-DD",
        expand=True,
        visible=False,
    )
    f_entrega_row = ft.Row(spacing=6, visible=False)

    f_receipt_label = ft.Text("Sin comprobante", size=12)
    f_receipt_preview = ft.Image(src=b"", height=100, fit=ft.BoxFit.CONTAIN, visible=False)

    # --- Controles de Ajustes ---
    s_user = ft.TextField(label="Tu nombre en este teléfono", value=db.get_setting("user_name", "Yo"))
    s_inicial = ft.TextField(
        label="Saldo Inicial Físico (USD $)",
        value=db.get_setting("saldo_inicial_usd", "0.0"),
        keyboard_type=ft.KeyboardType.NUMBER,
        expand=True,
    )
    s_cloud_url = ft.TextField(
        label="URL del Web App (Google Apps Script)",
        value=db.get_setting("cloud_url", ""),
        hint_text="https://script.google.com/macros/s/.../exec",
    )
    s_cloud_token = ft.TextField(
        label="Clave secreta (Token)",
        value=db.get_setting("cloud_token", ""),
        password=True,
        can_reveal_password=True,
    )

    content_host = ft.Column(expand=True, scroll=ft.ScrollMode.AUTO, spacing=10)
    busy_bar = ft.ProgressBar(visible=False)

    def set_busy(val: bool):
        state["busy"] = val
        busy_bar.visible = val
        page.update()

    async def copy_bs_value(monto_bs: float):
        use_comma = db.get_setting("copy_comma", "1") == "1"
        clean_txt = format_copy_bs(monto_bs, use_comma)
        await ft.Clipboard().set(clean_txt)
        toast(f"Copiado: {clean_txt}")

    async def copy_form_bs_action(e):
        moneda = f_moneda_deuda.value or "USD"
        monto_val = parse_number(f_monto.value)
        tasa_val = parse_number(f_tasa.value)
        if moneda == "USD_EN_BS":
            bs_val = round(monto_val * tasa_val, 2) if (monto_val > 0 and tasa_val > 0) else 0.0
        elif moneda == "VES":
            bs_val = round(monto_val, 2) if monto_val > 0 else 0.0
        else:
            bs_val = 0.0
        if bs_val <= 0:
            toast("Ingresa monto y tasa válidos primero.")
            return
        await copy_bs_value(bs_val)

    f_copy_bs_btn.on_click = copy_form_bs_action

    def recalculate_form_equiv(e=None):
        pal = get_palette(state["is_dark"])
        moneda = f_moneda_deuda.value or "USD"
        monto_val = parse_number(f_monto.value)

        if moneda == "USD":
            f_rate_box.visible = False
            f_monto.label = "Monto en USD ($)"
            f_copy_bs_btn.visible = False
            f_equiv_text.value = f"Monto en caja: ${monto_val:,.2f} USD"
            f_equiv_text.color = pal["primary"]
        elif moneda == "USD_EN_BS":
            f_rate_box.visible = True
            f_monto.label = "Monto en USD ($) entregados en Bs."
            if not (f_tasa.value or "").strip():
                if f_fuente_tasa.value == "BCV" and state["bcv"] > 0:
                    f_tasa.value = f"{state['bcv']:.2f}"
                elif f_fuente_tasa.value == "Paralelo" and state["paralelo"] > 0:
                    f_tasa.value = f"{state['paralelo']:.2f}"
            tasa_val = parse_number(f_tasa.value)
            bs_eq = round(monto_val * tasa_val, 2) if (monto_val > 0 and tasa_val > 0) else 0.0
            f_copy_bs_btn.visible = (bs_eq > 0)
            f_equiv_text.value = f"Deuda: ${monto_val:,.2f} USD  ->  Bs. {bs_eq:,.2f} (@ {tasa_val:,.2f})"
            f_equiv_text.color = pal["green_text"] if bs_eq > 0 else pal["amber_text"]
        else:
            f_rate_box.visible = True
            f_monto.label = "Monto en Bolívares (Bs.)"
            if not (f_tasa.value or "").strip():
                if f_fuente_tasa.value == "BCV" and state["bcv"] > 0:
                    f_tasa.value = f"{state['bcv']:.2f}"
                elif f_fuente_tasa.value == "Paralelo" and state["paralelo"] > 0:
                    f_tasa.value = f"{state['paralelo']:.2f}"
            tasa_val = parse_number(f_tasa.value)
            usd_eq = round(monto_val / tasa_val, 2) if tasa_val > 0 else 0.0
            f_copy_bs_btn.visible = (monto_val > 0)
            f_equiv_text.value = f"Equivale a: ${usd_eq:,.2f} USD (Bs. {monto_val:,.2f} / {tasa_val:,.2f})"
            f_equiv_text.color = pal["green_text"] if usd_eq > 0 else pal["amber_text"]

        closed_init = f_estatus_inicial.value in ("Cerrado_Fisico", "Cerrado_Bs")
        f_fecha_entrega.visible = closed_init
        f_entrega_row.visible = closed_init
        page.update()

    def apply_selected_rate_source(e=None):
        src_rate = f_fuente_tasa.value or "BCV"
        if src_rate == "BCV" and state["bcv"] > 0:
            f_tasa.value = f"{state['bcv']:.2f}"
        elif src_rate == "Paralelo" and state["paralelo"] > 0:
            f_tasa.value = f"{state['paralelo']:.2f}"
        recalculate_form_equiv()

    f_moneda_deuda.on_select = recalculate_form_equiv
    f_estatus_inicial.on_select = recalculate_form_equiv
    f_monto.on_change = recalculate_form_equiv
    f_tasa.on_change = recalculate_form_equiv
    f_fuente_tasa.on_select = apply_selected_rate_source

    def reset_form():
        state["receipt_bytes"] = None
        state["receipt_name"] = ""
        state["receipt_mime"] = "image/jpeg"
        f_tipo.value = "Entrada"
        f_titulo.value = ""
        f_detalle.value = ""
        f_fecha_compra.value = datetime.date.today().strftime("%Y-%m-%d")
        f_moneda_deuda.value = "USD"
        f_monto.value = ""
        f_fuente_tasa.value = "BCV"
        f_tasa.value = f"{state['bcv']:.2f}" if state["bcv"] > 0 else ""
        f_estatus_inicial.value = "Pendiente"
        f_fecha_entrega.value = datetime.date.today().strftime("%Y-%m-%d")
        f_receipt_label.value = "Sin comprobante"
        f_receipt_preview.src = b""
        f_receipt_preview.visible = False
        recalculate_form_equiv()

    async def refresh_rates_action(e=None):
        set_busy(True)
        res = await asyncio.to_thread(fetch_ve_rates)
        if res["bcv"] > 0:
            state["bcv"] = res["bcv"]
            db.set_setting("last_bcv", str(res["bcv"]))
        if res["paralelo"] > 0:
            state["paralelo"] = res["paralelo"]
            db.set_setting("last_paralelo", str(res["paralelo"]))
        if f_fuente_tasa.value in ("BCV", "Paralelo"):
            apply_selected_rate_source()
        set_busy(False)
        if res["error"]:
            toast(res["error"])
        else:
            toast(f"Tasas: BCV {state['bcv']:.2f} | Paralelo {state['paralelo']:.2f}")
        render_view()

    async def sync_cloud_action(e=None):
        if not is_cloud_active():
            toast("Activa la nube y coloca la URL en Nube / Ajustes.")
            return
        set_busy(True)
        res = await asyncio.to_thread(
            cloud_pull,
            db.get_setting("cloud_url", ""),
            db.get_setting("cloud_token", ""),
        )
        set_busy(False)
        if res.get("ok"):
            db.replace_all_from_cloud(
                float(res.get("saldo_inicial_usd", 0)),
                res.get("cajas", []),
                res.get("movements", []),
            )
            s_inicial.value = str(res.get("saldo_inicial_usd", 0))
            toast(f"Sincronizado: {len(res.get('cajas', []))} cajas.")
            render_view()
        else:
            toast(f"Error al sincronizar: {res.get('error', 'desconocido')}")

    async def toggle_theme_action(e):
        state["is_dark"] = not state["is_dark"]
        db.set_setting("theme_mode", "dark" if state["is_dark"] else "light")
        apply_theme()
        render_view()

    async def open_initial_balance_dialog(e):
        pal = get_palette(state["is_dark"])
        txt_ini = ft.TextField(
            label="Saldo Inicial Físico (USD $)",
            value=db.get_setting("saldo_inicial_usd", "0.0"),
            keyboard_type=ft.KeyboardType.NUMBER,
        )

        async def save_ini(ev):
            val = parse_number(txt_ini.value)
            db.set_setting("saldo_inicial_usd", str(val))
            s_inicial.value = str(val)
            page.pop_dialog()
            if is_cloud_active():
                set_busy(True)
                res = await asyncio.to_thread(
                    cloud_set_initial,
                    db.get_setting("cloud_url", ""),
                    db.get_setting("cloud_token", ""),
                    val,
                )
                set_busy(False)
                if not res.get("ok"):
                    toast(f"Guardado local, error en nube: {res.get('error')}")
                    render_view()
                    return
            toast(f"Saldo inicial físico: ${val:,.2f} USD")
            render_view()

        dlg = ft.AlertDialog(
            title=ft.Text("Editar Saldo Inicial Físico", color=pal["text"]),
            content=txt_ini,
            actions=[
                ft.TextButton(content="Cancelar", on_click=lambda _: page.pop_dialog()),
                ft.Button(content="Guardar", on_click=save_ini),
            ],
        )
        page.show_dialog(dlg)

    async def copy_ai_report_action(e):
        cajas = db.list_cajas_with_totals()
        stats = compute_savings(cajas)
        lines = [
            "Analiza este resumen de mi ahorro en USD FÍSICOS (Venezuela). Los pagos en Bolívares cierran deudas pero no se suman al ahorro físico:",
            "",
            f"- Saldo inicial físico: ${stats['saldo_ini']:,.2f}",
            f"- Entregado físico (+): +${stats['fisico_in']:,.2f}",
            f"- Pagado en físico (-): -${stats['fisico_out']:,.2f}",
            f"- Ahorro físico disponible actual: ${stats['saldo_fisico']:,.2f}",
            f"- Pendiente por cobrar: ${stats['por_cobrar_usd']:,.2f}",
            f"- Pendiente por pagar: ${stats['por_pagar_usd']:,.2f}",
            f"- Tasas ref: BCV {state['bcv']:.2f} | Paralelo {state['paralelo']:.2f}",
            "",
            "Cajas:",
        ]
        for c in cajas[:25]:
            ent = c.get("fecha_entrega") or "Pendiente"
            lines.append(
                f"* {c['titulo']} ({c['tipo']}) | Total ${c['total_cargo']:,.2f} | Físico ${c['total_abono_fisico']:,.2f} | En Bs ${c['total_abono_bs_eq']:,.2f} | Falta ${c['faltante']:,.2f} | Compra {c['fecha_compra']} | Ent {ent}"
            )
        await ft.Clipboard().set("\n".join(lines))
        toast("Reporte + prompt copiado.")

    async def pick_receipt_bytes():
        files = await file_picker.pick_files(
            dialog_title="Selecciona el comprobante",
            allow_multiple=False,
            file_type=ft.FilePickerFileType.IMAGE,
            with_data=True,
            compression_quality=70,
        )
        if not files:
            return None
        f = files[0]
        raw = None
        if f.bytes:
            raw = bytes(f.bytes)
        elif f.path and os.path.exists(f.path):
            with open(f.path, "rb") as fp:
                raw = fp.read()
        if not raw:
            toast("No se pudo leer la imagen.")
            return None
        name = f.name or "comprobante.jpg"
        guessed_mime, _ = mimetypes.guess_type(name)
        return raw, name, (guessed_mime or "image/jpeg")

    async def pick_form_receipt_action(e):
        picked = await pick_receipt_bytes()
        if not picked:
            return
        raw, name, mime = picked
        state["receipt_bytes"] = raw
        state["receipt_name"] = name
        state["receipt_mime"] = mime
        f_receipt_label.value = f"Adjunto: {name} ({len(raw) // 1024} KB)"
        f_receipt_preview.src = raw
        f_receipt_preview.visible = True
        page.update()

    def clear_form_receipt_action(e):
        state["receipt_bytes"] = None
        state["receipt_name"] = ""
        f_receipt_label.value = "Sin comprobante"
        f_receipt_preview.src = b""
        f_receipt_preview.visible = False
        page.update()

    async def open_date_picker_for(target_field: ft.TextField):
        def on_pick(ev):
            if ev.control.value:
                v = ev.control.value
                target_field.value = v.strftime("%Y-%m-%d") if hasattr(v, "strftime") else str(v)[:10]
                page.update()

        dp = ft.DatePicker(
            first_date=datetime.datetime(2020, 1, 1),
            last_date=datetime.datetime(2035, 12, 31),
            on_change=on_pick,
        )
        page.show_dialog(dp)

    # --- Guardar nueva Caja ---
    async def save_new_caja_action(e):
        titulo = (f_titulo.value or "").strip()
        if not titulo:
            toast("Escribe el nombre de la persona o título.")
            return

        moneda_deuda = f_moneda_deuda.value or "USD"
        monto_raw = parse_number(f_monto.value)
        if monto_raw <= 0:
            toast("Ingresa un monto mayor a 0.")
            return

        if moneda_deuda == "USD_EN_BS":
            tasa = parse_number(f_tasa.value)
            if tasa <= 0:
                toast("Ingresa una tasa válida en Bs.")
                return
            monto_usd = round(monto_raw, 2)
            monto_bs = round(monto_usd * tasa, 2)
            fuente_tasa = f_fuente_tasa.value or "Manual"
            moneda_origen = "VES"
        elif moneda_deuda == "VES":
            tasa = parse_number(f_tasa.value)
            if tasa <= 0:
                toast("Ingresa una tasa válida en Bs.")
                return
            monto_bs = round(monto_raw, 2)
            monto_usd = round(monto_bs / tasa, 2)
            fuente_tasa = f_fuente_tasa.value or "Manual"
            moneda_origen = "VES"
        else:
            monto_usd = round(monto_raw, 2)
            monto_bs = 0.0
            tasa = 0.0
            fuente_tasa = "USD Directo"
            moneda_origen = "USD"

        today_str = datetime.date.today().strftime("%Y-%m-%d")
        fecha_compra = (f_fecha_compra.value or "").strip() or today_str
        init_mode = f_estatus_inicial.value or "Pendiente"
        is_closed_now = init_mode in ("Cerrado_Fisico", "Cerrado_Bs")
        fecha_entrega = (f_fecha_entrega.value or "").strip() or fecha_compra

        user_who = db.get_setting("user_name", "Yo") or "Yo"
        caja_id = str(uuid.uuid4())
        cargo_id = str(uuid.uuid4())
        now_iso = datetime.datetime.now().isoformat(timespec="seconds")

        local_path = ""
        b64_data = ""
        if state["receipt_bytes"]:
            ext = os.path.splitext(state["receipt_name"])[1] or ".jpg"
            local_path = os.path.join(get_receipts_dir(), f"{cargo_id}{ext}")
            with open(local_path, "wb") as fp:
                fp.write(state["receipt_bytes"])
            b64_data = base64.b64encode(state["receipt_bytes"]).decode("utf-8")

        default_det = (
            f"Registrado en Bs. {monto_bs:,.2f} (@ {tasa:,.2f} {fuente_tasa})"
            if moneda_origen == "VES"
            else "Registro inicial"
        )
        caja_obj = {
            "id": caja_id,
            "titulo": titulo,
            "tipo": f_tipo.value or "Entrada",
            "fecha_compra": fecha_compra,
            "fecha_entrega": fecha_entrega if is_closed_now else "",
            "estatus": "Entregado" if is_closed_now else "Pendiente",
            "registrado_por": user_who,
            "updated_at": now_iso,
        }
        cargo_mov = {
            "id": cargo_id,
            "caja_id": caja_id,
            "clase": "Cargo",
            "fecha": fecha_compra,
            "detalle": (f_detalle.value or "").strip() or default_det,
            "moneda_origen": moneda_origen,
            "monto_usd": monto_usd,
            "monto_bs": monto_bs,
            "tasa": tasa,
            "fuente_tasa": fuente_tasa,
            "registrado_por": user_who,
            "comprobante_url": "",
            "comprobante_local": local_path,
            "updated_at": now_iso,
        }

        abono_mov = None
        if init_mode == "Cerrado_Fisico":
            abono_mov = {
                "id": str(uuid.uuid4()),
                "caja_id": caja_id,
                "clase": "Abono",
                "fecha": fecha_entrega,
                "detalle": "Entregado / Pagado en USD Físico",
                "moneda_origen": "USD",
                "monto_usd": monto_usd,
                "monto_bs": 0.0,
                "tasa": 0.0,
                "fuente_tasa": "USD Físico",
                "registrado_por": user_who,
                "comprobante_url": "",
                "comprobante_local": "",
                "updated_at": now_iso,
            }
        elif init_mode == "Cerrado_Bs":
            ref_tasa = tasa if tasa > 0 else (state["bcv"] if state["bcv"] > 0 else state["paralelo"])
            abono_bs = monto_bs if monto_bs > 0 else round(monto_usd * ref_tasa, 2)
            abono_mov = {
                "id": str(uuid.uuid4()),
                "caja_id": caja_id,
                "clase": "Abono",
                "fecha": fecha_entrega,
                "detalle": "Pagado en Bolívares (No afecta físico)",
                "moneda_origen": "VES",
                "monto_usd": monto_usd,
                "monto_bs": abono_bs,
                "tasa": ref_tasa,
                "fuente_tasa": fuente_tasa if tasa > 0 else ("BCV" if state["bcv"] > 0 else "Manual"),
                "registrado_por": user_who,
                "comprobante_url": "",
                "comprobante_local": "",
                "updated_at": now_iso,
            }

        if is_cloud_active():
            set_busy(True)
            url = db.get_setting("cloud_url", "")
            tok = db.get_setting("cloud_token", "")
            res1 = await asyncio.to_thread(
                cloud_upsert_mov,
                url,
                tok,
                cargo_mov,
                caja_obj,
                b64_data,
                state["receipt_name"] or f"comp_{cargo_id}.jpg",
                state["receipt_mime"],
            )
            if res1.get("ok") and res1.get("comprobante_url"):
                cargo_mov["comprobante_url"] = res1["comprobante_url"]
            if res1.get("ok") and abono_mov:
                await asyncio.to_thread(cloud_upsert_mov, url, tok, abono_mov, caja_obj)
            set_busy(False)
            if not res1.get("ok"):
                toast(f"Guardado local, error nube: {res1.get('error')}")

        db.upsert_caja(caja_obj)
        db.upsert_mov(cargo_mov)
        if abono_mov:
            db.upsert_mov(abono_mov)

        reset_form()
        state["tab"] = 0
        if page.navigation_bar:
            page.navigation_bar.selected_index = 0
        toast(f"Caja '{titulo}' creada.")
        render_view()

    # --- Diálogo unificado para Abono / Cierre / Cargo ---
    async def open_mov_dialog(caja: dict, clase: str, full_close: bool = False):
        pal = get_palette(state["is_dark"])
        is_abono = (clase == "Abono")
        dlg_state = {"bytes": None, "name": "", "mime": "image/jpeg"}

        d_metodo = ft.Dropdown(
            label="¿En qué moneda?" if is_abono else "Cargo registrado en",
            value="USD",
            options=[
                ft.DropdownOption(
                    key="USD",
                    text="USD Físico (Suma/Resta ahorro)" if is_abono else "Dólares directos (USD $)",
                ),
                ft.DropdownOption(
                    key="VES",
                    text="Bolívares Bs. (Cierra deuda, NO afecta físico)" if is_abono else "En Bolívares (pones $ o Bs. + tasa)",
                ),
            ],
        )

        default_usd = f"{caja['faltante']:.2f}" if (is_abono and caja["faltante"] > 0) else ""
        d_usd = ft.TextField(
            label="Monto en USD ($)" + (f" (Falta ${caja['faltante']:,.2f})" if is_abono else ""),
            value=default_usd,
            keyboard_type=ft.KeyboardType.NUMBER,
            read_only=full_close,
        )
        d_fuente = ft.Dropdown(
            label="Tasa aplicada",
            value="BCV",
            options=[
                ft.DropdownOption(key="BCV", text="Tasa BCV"),
                ft.DropdownOption(key="Paralelo", text="Paralelo / USDT"),
                ft.DropdownOption(key="Manual", text="Tasa escrita (Manual)"),
            ],
        )
        init_rate = state["bcv"] if state["bcv"] > 0 else state["paralelo"]
        d_tasa = ft.TextField(
            label="Tasa Bs/$",
            value=f"{init_rate:.2f}" if init_rate > 0 else "",
            keyboard_type=ft.KeyboardType.NUMBER,
        )
        init_bs_val = round(parse_number(default_usd) * init_rate, 2) if (default_usd and init_rate > 0) else 0.0
        d_bs = ft.TextField(
            label="Monto en Bolívares (Bs.)",
            value=f"{init_bs_val:.2f}" if init_bs_val > 0 else "",
            keyboard_type=ft.KeyboardType.NUMBER,
            expand=True,
        )
        d_impact = ft.Text("", size=12, weight=ft.FontWeight.BOLD)

        async def copy_dlg_bs(ev):
            val = parse_number(d_bs.value)
            if val <= 0:
                toast("No hay monto en Bs. para copiar.")
                return
            await copy_bs_value(val)

        d_bs_box = ft.Column(
            spacing=8,
            visible=False,
            controls=[
                d_fuente,
                d_tasa,
                ft.Row(
                    spacing=6,
                    controls=[
                        d_bs,
                        ft.IconButton(
                            icon=ft.Icons.COPY,
                            tooltip="Copiar Bs limpio",
                            icon_color=pal["primary"],
                            on_click=copy_dlg_bs,
                        ),
                    ],
                ),
            ],
        )

        d_fecha = ft.TextField(
            label="Fecha",
            value=datetime.date.today().strftime("%Y-%m-%d"),
        )
        d_detalle = ft.TextField(
            label="Nota (opcional)",
            value="Cierre completo" if full_close else "",
            hint_text="Ej: Pagó a BCV, abono en efectivo, nuevo préstamo...",
        )
        d_comp_lbl = ft.Text("Sin foto", size=11, color=pal["subtext"])

        def refresh_impact_label():
            mon = d_metodo.value or "USD"
            usd_v = parse_number(d_usd.value)
            d_bs_box.visible = (mon == "VES")
            if not is_abono:
                d_impact.value = f"Se sumará +${usd_v:,.2f} a esta caja."
                d_impact.color = pal["primary"]
            elif mon == "USD":
                verb = "Sumará +" if caja["tipo"] == "Entrada" else "Restará -"
                d_impact.value = f"{verb}${usd_v:,.2f} en tu Ahorro Físico."
                d_impact.color = pal["green_text"] if caja["tipo"] == "Entrada" else pal["red_text"]
            else:
                d_impact.value = f"Rebaja ${usd_v:,.2f} de la caja. NO altera tu Ahorro Físico."
                d_impact.color = pal["amber_text"]
            page.update()

        def on_usd_change(e=None):
            if (d_metodo.value or "USD") == "VES":
                usd_v = parse_number(d_usd.value)
                ts = parse_number(d_tasa.value)
                if ts > 0 and usd_v >= 0:
                    d_bs.value = f"{usd_v * ts:.2f}"
            refresh_impact_label()

        def on_bs_change(e=None):
            bs_v = parse_number(d_bs.value)
            ts = parse_number(d_tasa.value)
            if ts > 0 and not full_close:
                d_usd.value = f"{bs_v / ts:.2f}"
            refresh_impact_label()

        def on_tasa_change(e=None):
            usd_v = parse_number(d_usd.value)
            ts = parse_number(d_tasa.value)
            if ts > 0:
                d_bs.value = f"{usd_v * ts:.2f}"
            refresh_impact_label()

        def on_rate_src(e=None):
            if d_fuente.value == "BCV" and state["bcv"] > 0:
                d_tasa.value = f"{state['bcv']:.2f}"
            elif d_fuente.value == "Paralelo" and state["paralelo"] > 0:
                d_tasa.value = f"{state['paralelo']:.2f}"
            on_tasa_change()

        d_metodo.on_select = lambda _: on_usd_change()
        d_usd.on_change = on_usd_change
        d_bs.on_change = on_bs_change
        d_tasa.on_change = on_tasa_change
        d_fuente.on_select = on_rate_src
        refresh_impact_label()

        async def pick_dlg_img(ev):
            picked = await pick_receipt_bytes()
            if not picked:
                return
            raw, name, mime = picked
            dlg_state["bytes"] = raw
            dlg_state["name"] = name
            dlg_state["mime"] = mime
            d_comp_lbl.value = f"Adjunto: {name}"
            page.update()

        async def save_dlg(ev):
            mon = d_metodo.value or "USD"
            m_usd = round(parse_number(d_usd.value), 2)
            if m_usd <= 0:
                toast("Ingresa un monto válido en USD.")
                return

            if is_abono and caja["faltante"] > 0 and m_usd > caja["faltante"] + 0.01:
                toast(f"Supera el faltante (${caja['faltante']:,.2f}).")
                return

            if mon == "VES":
                ts = parse_number(d_tasa.value)
                m_bs = round(parse_number(d_bs.value), 2)
                if ts <= 0 and m_bs > 0:
                    ts = round(m_bs / m_usd, 2)
                if m_bs <= 0 and ts > 0:
                    m_bs = round(m_usd * ts, 2)
                if ts <= 0 or m_bs <= 0:
                    toast("Indica una tasa y monto en Bs. válidos.")
                    return
                f_rate = d_fuente.value or "Manual"
            else:
                m_bs = 0.0
                ts = 0.0
                f_rate = "USD Físico"

            mov_id = str(uuid.uuid4())
            fecha_val = (d_fecha.value or "").strip() or datetime.date.today().strftime("%Y-%m-%d")
            local_p = ""
            b64 = ""
            if dlg_state["bytes"]:
                ext = os.path.splitext(dlg_state["name"])[1] or ".jpg"
                local_p = os.path.join(get_receipts_dir(), f"{mov_id}{ext}")
                with open(local_p, "wb") as fp:
                    fp.write(dlg_state["bytes"])
                b64 = base64.b64encode(dlg_state["bytes"]).decode("utf-8")

            default_note = (
                ("Pago en Bs (No afecta físico)" if mon == "VES" else "Entrega en USD Físico")
                if is_abono
                else (f"Cargo en Bs. {m_bs:,.2f} (@ {ts:,.2f} {f_rate})" if mon == "VES" else "Cargo adicional")
            )
            mov = {
                "id": mov_id,
                "caja_id": caja["id"],
                "clase": clase,
                "fecha": fecha_val,
                "detalle": (d_detalle.value or "").strip() or default_note,
                "moneda_origen": mon,
                "monto_usd": m_usd,
                "monto_bs": m_bs,
                "tasa": ts,
                "fuente_tasa": f_rate,
                "registrado_por": db.get_setting("user_name", "Yo") or "Yo",
                "comprobante_url": "",
                "comprobante_local": local_p,
                "updated_at": datetime.datetime.now().isoformat(timespec="seconds"),
            }
            page.pop_dialog()
            db.upsert_mov(mov)
            updated_caja = db.recalculate_and_sync_caja_status(caja["id"], close_date=fecha_val)

            if is_cloud_active():
                set_busy(True)
                res = await asyncio.to_thread(
                    cloud_upsert_mov,
                    db.get_setting("cloud_url", ""),
                    db.get_setting("cloud_token", ""),
                    mov,
                    updated_caja,
                    b64,
                    dlg_state["name"] or f"comp_{mov_id}.jpg",
                    dlg_state["mime"],
                )
                set_busy(False)
                if res.get("ok") and res.get("comprobante_url"):
                    mov["comprobante_url"] = res["comprobante_url"]
                    db.upsert_mov(mov)
                elif not res.get("ok"):
                    toast(f"Guardado local, error nube: {res.get('error')}")

            toast("Guardado correctamente.")
            render_view()

        if full_close:
            title_lbl = f"Cerrar '{caja['titulo']}'"
        elif is_abono:
            title_lbl = f"Abonar a '{caja['titulo']}'"
        else:
            title_lbl = f"Nuevo cargo a '{caja['titulo']}'"

        dlg = ft.AlertDialog(
            title=ft.Text(title_lbl, color=pal["text"], size=17),
            content=ft.Column(
                tight=True,
                scroll=ft.ScrollMode.AUTO,
                spacing=8,
                width=310,
                controls=[
                    d_metodo,
                    d_usd,
                    d_bs_box,
                    d_impact,
                    d_fecha,
                    d_detalle,
                    ft.Row(
                        spacing=8,
                        controls=[
                            ft.OutlinedButton(content="Foto", icon=ft.Icons.ADD_PHOTO_ALTERNATE, on_click=pick_dlg_img),
                            d_comp_lbl,
                        ],
                    ),
                ],
            ),
            actions=[
                ft.TextButton(content="Cancelar", on_click=lambda _: page.pop_dialog()),
                ft.Button(content="Confirmar", on_click=save_dlg),
            ],
        )
        page.show_dialog(dlg)

    async def open_receipt_dialog(m: dict):
        pal = get_palette(state["is_dark"])
        url = (m.get("comprobante_url") or "").strip()
        local_p = (m.get("comprobante_local") or "").strip()
        src = local_p if (local_p and os.path.exists(local_p)) else url
        if not src:
            toast("Sin comprobante guardado.")
            return

        async def open_browser(ev):
            if url:
                await ft.UrlLauncher().launch_url(url)

        actions = [ft.TextButton(content="Cerrar", on_click=lambda _: page.pop_dialog())]
        if url:
            actions.insert(0, ft.OutlinedButton(content="Abrir en navegador", icon=ft.Icons.OPEN_IN_NEW, on_click=open_browser))

        dlg = ft.AlertDialog(
            title=ft.Text("Comprobante", color=pal["text"]),
            content=ft.Container(
                width=310,
                height=360,
                content=ft.Image(
                    src=src,
                    fit=ft.BoxFit.CONTAIN,
                    error_content=ft.Text("No se pudo previsualizar. Usa 'Abrir en navegador'.", color=pal["subtext"]),
                ),
            ),
            actions=actions,
        )
        page.show_dialog(dlg)

    async def open_caja_detail_dialog(caja: dict):
        pal = get_palette(state["is_dark"])

        async def delete_single_mov(mov: dict):
            page.pop_dialog()
            db.delete_mov(mov["id"])
            updated_caja = db.recalculate_and_sync_caja_status(caja["id"])
            if is_cloud_active():
                set_busy(True)
                await asyncio.to_thread(
                    cloud_delete_mov,
                    db.get_setting("cloud_url", ""),
                    db.get_setting("cloud_token", ""),
                    mov["id"],
                    updated_caja,
                )
                set_busy(False)
            toast("Movimiento eliminado.")
            render_view()

        async def delete_whole_caja(ev):
            page.pop_dialog()
            db.delete_caja(caja["id"])
            if is_cloud_active():
                set_busy(True)
                await asyncio.to_thread(
                    cloud_delete_caja,
                    db.get_setting("cloud_url", ""),
                    db.get_setting("cloud_token", ""),
                    caja["id"],
                )
                set_busy(False)
            toast(f"Caja '{caja['titulo']}' eliminada.")
            render_view()

        mov_rows = []
        for m in caja["movimientos"]:
            is_ab = (m["clase"] == "Abono")
            is_ves = (m["moneda_origen"] == "VES")
            if is_ab:
                badge_txt = "ABONO EN BS" if is_ves else "ABONO FÍSICO"
                badge_bg = pal["amber_bg"] if is_ves else pal["green_bg"]
                badge_fg = pal["amber_text"] if is_ves else pal["green_text"]
                sign = "-"
            else:
                badge_txt = "CARGO EN BS" if is_ves else "CARGO ($)"
                badge_bg = pal["card"]
                badge_fg = pal["primary"]
                sign = "+"

            has_img = bool((m.get("comprobante_url") or "").strip()) or bool(
                (m.get("comprobante_local") or "").strip() and os.path.exists(m.get("comprobante_local", ""))
            )

            btns = []
            if is_ves and float(m.get("monto_bs", 0)) > 0:
                btns.append(
                    ft.IconButton(
                        icon=ft.Icons.COPY,
                        icon_size=16,
                        tooltip="Copiar Bs limpio",
                        icon_color=pal["primary"],
                        on_click=lambda e, v=float(m["monto_bs"]): page.run_task(copy_bs_value, v),
                    )
                )
            if has_img:
                btns.append(
                    ft.IconButton(
                        icon=ft.Icons.IMAGE,
                        icon_size=16,
                        tooltip="Ver comprobante",
                        icon_color=pal["primary"],
                        on_click=lambda e, item=m: (page.pop_dialog(), page.run_task(open_receipt_dialog, item)),
                    )
                )
            btns.append(
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    icon_size=16,
                    tooltip="Eliminar",
                    icon_color=pal["red_text"],
                    on_click=lambda e, item=m: page.run_task(delete_single_mov, item),
                )
            )

            bs_txt = (
                f"Bs. {float(m['monto_bs']):,.2f} @ {float(m['tasa']):,.2f} ({m['fuente_tasa']})"
                if is_ves and float(m.get("monto_bs", 0)) > 0
                else ""
            )
            mov_rows.append(
                ft.Container(
                    padding=ft.Padding.all(10),
                    border_radius=ft.BorderRadius.all(8),
                    bgcolor=pal["card_alt"],
                    border=ft.Border.all(1, pal["border"]),
                    content=ft.Column(
                        spacing=3,
                        controls=[
                            ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Container(
                                        padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                                        border_radius=ft.BorderRadius.all(6),
                                        bgcolor=badge_bg,
                                        content=ft.Text(badge_txt, size=10, weight=ft.FontWeight.BOLD, color=badge_fg),
                                    ),
                                    ft.Text(f"{sign}${float(m['monto_usd']):,.2f}", weight=ft.FontWeight.BOLD, color=badge_fg),
                                ],
                            ),
                            ft.Text(m["detalle"] or m["clase"], size=13, color=pal["text"]),
                            *([ft.Text(bs_txt, size=11, color=pal["subtext"])] if bs_txt else []),
                            ft.Row(
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                                controls=[
                                    ft.Text(f"{m['fecha']} • {m['registrado_por']}", size=11, color=pal["subtext"]),
                                    ft.Row(spacing=0, controls=btns),
                                ],
                            ),
                        ],
                    ),
                )
            )

        ent_txt = caja.get("fecha_entrega") or "Pendiente"
        summary_line = (
            f"Total: ${caja['total_cargo']:,.2f}  |  Falta: ${caja['faltante']:,.2f}\n"
            f"Entregado Físico: ${caja['total_abono_fisico']:,.2f}  |  En Bs: ${caja['total_abono_bs_eq']:,.2f}\n"
            f"Compra: {caja['fecha_compra']}  •  Entrega: {ent_txt}"
        )

        dlg = ft.AlertDialog(
            title=ft.Text(caja["titulo"], color=pal["text"], size=18),
            content=ft.Container(
                width=330,
                height=380,
                content=ft.Column(
                    scroll=ft.ScrollMode.AUTO,
                    spacing=8,
                    controls=[
                        ft.Text(summary_line, size=12, color=pal["subtext"]),
                        ft.Divider(height=1, color=pal["border"]),
                        *mov_rows,
                    ],
                ),
            ),
            actions=[
                ft.TextButton(
                    content="Eliminar",
                    style=ft.ButtonStyle(color=pal["red_text"]),
                    on_click=delete_whole_caja,
                ),
                ft.TextButton(content="Cerrar", on_click=lambda _: page.pop_dialog()),
            ],
        )
        page.show_dialog(dlg)

    # --- Vistas principales ---
    home_search_box = ft.TextField(
        hint_text="Buscar (Ana, Juan, Internet...)",
        value=state["search"],
        prefix_icon=ft.Icons.SEARCH,
        dense=True,
    )
    home_cards_col = ft.Column(spacing=10)

    def build_home_view(pal: dict):
        cajas = db.list_cajas_with_totals()
        stats = compute_savings(cajas)
        cloud_on = is_cloud_active()

        header = ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Column(
                    spacing=1,
                    controls=[
                        ft.Text("Ahorros USD", size=22, weight=ft.FontWeight.BOLD, color=pal["text"]),
                        ft.Text(
                            "Google Sync activo" if cloud_on else "Modo local",
                            size=12,
                            color=pal["green_text"] if cloud_on else pal["subtext"],
                        ),
                    ],
                ),
                ft.Row(
                    spacing=0,
                    controls=[
                        ft.IconButton(icon=ft.Icons.SYNC, tooltip="Sincronizar", icon_color=pal["primary"], on_click=sync_cloud_action),
                        ft.IconButton(icon=ft.Icons.CURRENCY_EXCHANGE, tooltip="Tasas", icon_color=pal["text"], on_click=refresh_rates_action),
                        ft.IconButton(
                            icon=ft.Icons.LIGHT_MODE if state["is_dark"] else ft.Icons.DARK_MODE,
                            tooltip="Tema",
                            icon_color=pal["text"],
                            on_click=toggle_theme_action,
                        ),
                    ],
                ),
            ],
        )

        rates_bar = ft.Container(
            padding=ft.Padding.symmetric(horizontal=12, vertical=6),
            border_radius=ft.BorderRadius.all(8),
            bgcolor=pal["card_alt"],
            border=ft.Border.all(1, pal["border"]),
            content=ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Text(
                        f"BCV: Bs. {state['bcv']:.2f}" if state["bcv"] > 0 else "BCV: --",
                        size=12,
                        color=pal["text"],
                    ),
                    ft.Text(
                        f"Paralelo: Bs. {state['paralelo']:.2f}" if state["paralelo"] > 0 else "Paralelo: --",
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=pal["primary"],
                    ),
                ],
            ),
        )

        saldo_color = pal["green_text"] if stats["saldo_fisico"] >= 0 else pal["red_text"]
        summary_card = ft.Container(
            padding=ft.Padding.all(14),
            border_radius=ft.BorderRadius.all(14),
            bgcolor=pal["card"],
            border=ft.Border.all(1, pal["border"]),
            content=ft.Column(
                spacing=8,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text("Ahorro Físico (USD $)", size=13, color=pal["subtext"]),
                            ft.TextButton(
                                content=f"Inicial: ${stats['saldo_ini']:,.2f}",
                                icon=ft.Icons.EDIT,
                                on_click=open_initial_balance_dialog,
                            ),
                        ],
                    ),
                    ft.Text(f"${stats['saldo_fisico']:,.2f}", size=32, weight=ft.FontWeight.BOLD, color=saldo_color),
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text(f"Por cobrar: ${stats['por_cobrar_usd']:,.2f}", size=12, weight=ft.FontWeight.W_600, color=pal["amber_text"]),
                            ft.Text(f"Por pagar: ${stats['por_pagar_usd']:,.2f}", size=12, weight=ft.FontWeight.W_600, color=pal["red_text"]),
                        ],
                    ),
                    ft.Row(
                        spacing=8,
                        controls=[
                            ft.Button(
                                content="Nueva Caja",
                                icon=ft.Icons.ADD,
                                expand=True,
                                on_click=lambda _: (
                                    reset_form(),
                                    state.update({"tab": 1}),
                                    setattr(page.navigation_bar, "selected_index", 1),
                                    render_view(),
                                ),
                            ),
                            ft.OutlinedButton(
                                content="Reporte IA",
                                icon=ft.Icons.AUTO_AWESOME,
                                on_click=copy_ai_report_action,
                            ),
                        ],
                    ),
                ],
            ),
        )

        filter_items = [
            ("Todos", f"Todas ({len(cajas)})"),
            ("Pendiente", f"Pendientes ({stats['pendientes_count']})"),
            ("Entregado", f"Cerradas ({stats['cerradas_count']})"),
            ("Entrada", "Por cobrar"),
            ("Salida", "Por pagar"),
        ]
        filter_row = ft.Row(
            scroll=ft.ScrollMode.AUTO,
            spacing=6,
            controls=[
                ft.Button(
                    content=label,
                    bgcolor=pal["primary"] if state["filter"] == key else pal["card_alt"],
                    color=ft.Colors.WHITE if state["filter"] == key else pal["text"],
                    on_click=lambda e, k=key: (state.update({"filter": k}), render_view()),
                )
                for key, label in filter_items
            ],
        )

        def render_cards_only():
            q = state["search"].strip().lower()
            filtered = []
            for c in cajas:
                if state["filter"] in ("Pendiente", "Entregado") and c["estatus"] != state["filter"]:
                    continue
                if state["filter"] in ("Entrada", "Salida") and c["tipo"] != state["filter"]:
                    continue
                if q:
                    notes = " ".join(m.get("detalle", "") for m in c["movimientos"])
                    blob = f"{c['titulo']} {c['fecha_compra']} {notes}".lower()
                    if q not in blob:
                        continue
                filtered.append(c)

            cards = []
            if not filtered:
                cards.append(
                    ft.Container(
                        padding=ft.Padding.all(22),
                        border_radius=ft.BorderRadius.all(12),
                        bgcolor=pal["card"],
                        border=ft.Border.all(1, pal["border"]),
                        alignment=ft.Alignment.CENTER,
                        content=ft.Text("No hay registros aquí.", color=pal["subtext"]),
                    )
                )
            else:
                for c in filtered:
                    is_done = (c["estatus"] == "Entregado")
                    is_in = (c["tipo"] == "Entrada")
                    card_bg = pal["green_bg"] if is_done else pal["card"]
                    card_border = pal["green_border"] if is_done else pal["amber_border"]

                    tipo_txt = "COBRAR" if is_in else "PAGAR"
                    tipo_bg = pal["teal_bg"] if is_in else pal["red_bg"]
                    tipo_fg = pal["teal_text"] if is_in else pal["red_text"]

                    if is_done:
                        right_lbl = f"${c['total_cargo']:,.2f}"
                        right_col = pal["green_text"]
                        if c["total_abono_fisico"] > 0 and c["total_abono_bs_eq"] <= 0.01:
                            status_txt = "ENTREGADO FÍSICO" if is_in else "PAGADO FÍSICO"
                        elif c["total_abono_bs_eq"] > 0 and c["total_abono_fisico"] <= 0.01:
                            status_txt = "CERRADO EN BS"
                        else:
                            status_txt = f"CERRADO (${c['total_abono_fisico']:,.0f} Fís / ${c['total_abono_bs_eq']:,.0f} Bs)"
                    else:
                        right_lbl = f"${c['faltante']:,.2f}"
                        right_col = pal["amber_text"]
                        status_txt = ""

                    sub_line_controls = []
                    if not is_done and c["total_abono"] > 0 and c["total_cargo"] > 0:
                        prog = max(0.0, min(1.0, c["total_abono"] / c["total_cargo"]))
                        sub_line_controls.append(
                            ft.ProgressBar(value=prog, color=pal["primary"], bgcolor=pal["border"])
                        )
                        sub_line_controls.append(
                            ft.Text(
                                f"Abonado ${c['total_abono']:,.2f} de ${c['total_cargo']:,.2f}",
                                size=12,
                                color=pal["text"],
                            )
                        )

                    bs_cargos = sum(
                        float(m.get("monto_bs") or 0)
                        for m in c["movimientos"]
                        if m["clase"] == "Cargo" and m["moneda_origen"] == "VES"
                    )
                    fecha_txt = f"Compra: {c['fecha_compra']}"
                    if c.get("fecha_entrega"):
                        fecha_txt += f"  •  Entrega: {c['fecha_entrega']}"
                    elif bs_cargos > 0:
                        fecha_txt += f"  •  Bs. {bs_cargos:,.2f}"

                    actions = []
                    if not is_done:
                        actions.extend(
                            [
                                ft.Button(
                                    content="+ Abono",
                                    bgcolor=pal["primary"],
                                    color=ft.Colors.WHITE,
                                    on_click=lambda e, item=c: page.run_task(open_mov_dialog, item, "Abono", False),
                                ),
                                ft.Button(
                                    content="Cerrar",
                                    bgcolor=pal["green_border"],
                                    color=ft.Colors.WHITE,
                                    on_click=lambda e, item=c: page.run_task(open_mov_dialog, item, "Abono", True),
                                ),
                                ft.OutlinedButton(
                                    content="+ Cargo",
                                    on_click=lambda e, item=c: page.run_task(open_mov_dialog, item, "Cargo", False),
                                ),
                            ]
                        )
                    else:
                        actions.append(
                            ft.OutlinedButton(
                                content="+ Cargo",
                                on_click=lambda e, item=c: page.run_task(open_mov_dialog, item, "Cargo", False),
                            )
                        )
                    actions.append(
                        ft.TextButton(
                            content="Ver",
                            on_click=lambda e, item=c: page.run_task(open_caja_detail_dialog, item),
                        )
                    )

                    card_items = [
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Row(
                                    spacing=6,
                                    expand=True,
                                    controls=[
                                        ft.Container(
                                            padding=ft.Padding.symmetric(horizontal=7, vertical=2),
                                            border_radius=ft.BorderRadius.all(6),
                                            bgcolor=tipo_bg,
                                            content=ft.Text(tipo_txt, size=10, weight=ft.FontWeight.BOLD, color=tipo_fg),
                                        ),
                                        ft.Text(c["titulo"], size=16, weight=ft.FontWeight.BOLD, color=pal["text"], expand=True),
                                    ],
                                ),
                                ft.Text(right_lbl, size=18, weight=ft.FontWeight.BOLD, color=right_col),
                            ],
                        ),
                        *sub_line_controls,
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Text(fecha_txt, size=11, color=pal["subtext"]),
                                *(
                                    [
                                        ft.Container(
                                            padding=ft.Padding.symmetric(horizontal=7, vertical=2),
                                            border_radius=ft.BorderRadius.all(12),
                                            bgcolor=pal["green_border"],
                                            content=ft.Text(status_txt, size=10, weight=ft.FontWeight.BOLD, color=ft.Colors.WHITE),
                                        )
                                    ]
                                    if status_txt
                                    else []
                                ),
                            ],
                        ),
                        ft.Row(wrap=True, spacing=6, run_spacing=6, controls=actions),
                    ]

                    cards.append(
                        ft.Container(
                            padding=ft.Padding.all(13),
                            border_radius=ft.BorderRadius.all(12),
                            bgcolor=card_bg,
                            border=ft.Border.all(1.5, card_border),
                            content=ft.Column(spacing=6, controls=card_items),
                        )
                    )

            home_cards_col.controls = cards

        def on_search_change(e):
            state["search"] = e.control.value or ""
            render_cards_only()
            home_cards_col.update()

        if (home_search_box.value or "") != state["search"]:
            home_search_box.value = state["search"]
        home_search_box.on_change = on_search_change
        render_cards_only()

        return [header, rates_bar, summary_card, home_search_box, filter_row, home_cards_col]

    def build_form_view(pal: dict):
        f_rate_box.controls = [
            ft.Row(controls=[ft.Container(expand=True, content=f_fuente_tasa)]),
            ft.Row(
                spacing=8,
                controls=[
                    f_tasa,
                    ft.OutlinedButton(content="Tasas hoy", icon=ft.Icons.REFRESH, on_click=refresh_rates_action),
                ],
            ),
        ]
        f_entrega_row.controls = [
            f_fecha_entrega,
            ft.IconButton(
                icon=ft.Icons.EVENT_AVAILABLE,
                icon_color=pal["primary"],
                on_click=lambda _: page.run_task(open_date_picker_for, f_fecha_entrega),
            ),
        ]

        form_card = ft.Container(
            padding=ft.Padding.all(15),
            border_radius=ft.BorderRadius.all(14),
            bgcolor=pal["card"],
            border=ft.Border.all(1, pal["border"]),
            content=ft.Column(
                spacing=10,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text("Nueva Caja", size=19, weight=ft.FontWeight.BOLD, color=pal["text"]),
                            ft.TextButton(content="Limpiar", on_click=lambda _: (reset_form(), render_view())),
                        ],
                    ),
                    ft.Row(controls=[ft.Container(expand=True, content=f_tipo)]),
                    f_titulo,
                    f_detalle,
                    ft.Row(
                        spacing=6,
                        controls=[
                            f_fecha_compra,
                            ft.IconButton(
                                icon=ft.Icons.CALENDAR_MONTH,
                                icon_color=pal["primary"],
                                on_click=lambda _: page.run_task(open_date_picker_for, f_fecha_compra),
                            ),
                        ],
                    ),
                    ft.Row(controls=[ft.Container(expand=True, content=f_moneda_deuda)]),
                    f_monto,
                    f_rate_box,
                    ft.Column(spacing=6, controls=[f_equiv_text, f_copy_bs_btn]),
                    ft.Row(controls=[ft.Container(expand=True, content=f_estatus_inicial)]),
                    f_entrega_row,
                    ft.Container(
                        padding=ft.Padding.all(10),
                        border_radius=ft.BorderRadius.all(10),
                        bgcolor=pal["card_alt"],
                        border=ft.Border.all(1, pal["border"]),
                        content=ft.Column(
                            spacing=6,
                            controls=[
                                ft.Text("Comprobante (opcional)", weight=ft.FontWeight.BOLD, size=13, color=pal["text"]),
                                f_receipt_label,
                                f_receipt_preview,
                                ft.Row(
                                    spacing=8,
                                    controls=[
                                        ft.OutlinedButton(
                                            content="Adjuntar imagen",
                                            icon=ft.Icons.ADD_PHOTO_ALTERNATE,
                                            on_click=pick_form_receipt_action,
                                        ),
                                        ft.TextButton(content="Quitar", on_click=clear_form_receipt_action),
                                    ],
                                ),
                            ],
                        ),
                    ),
                    ft.Button(
                        content="Guardar Caja",
                        icon=ft.Icons.SAVE,
                        bgcolor=pal["primary"],
                        color=ft.Colors.WHITE,
                        height=46,
                        on_click=save_new_caja_action,
                    ),
                ],
            ),
        )
        return [form_card]

    def build_settings_view(pal: dict):
        sw_theme = ft.Switch(label="Modo Oscuro", value=state["is_dark"], on_change=toggle_theme_action)
        sw_comma = ft.Switch(
            label="Copiar Bs con coma (2550,50) — Apagado = punto",
            value=db.get_setting("copy_comma", "1") == "1",
            on_change=lambda e: (
                db.set_setting("copy_comma", "1" if e.control.value else "0"),
                toast("Formato guardado."),
            ),
        )
        sw_cloud = ft.Switch(
            label="Activar sincronización en Google",
            value=db.get_setting("cloud_enabled", "0") == "1",
        )

        async def save_settings_action(e):
            db.set_setting("user_name", (s_user.value or "Yo").strip() or "Yo")
            ini_val = parse_number(s_inicial.value)
            db.set_setting("saldo_inicial_usd", str(ini_val))
            db.set_setting("cloud_enabled", "1" if sw_cloud.value else "0")
            db.set_setting("cloud_url", (s_cloud_url.value or "").strip())
            db.set_setting("cloud_token", (s_cloud_token.value or "").strip())

            if is_cloud_active():
                set_busy(True)
                res = await asyncio.to_thread(
                    cloud_set_initial,
                    db.get_setting("cloud_url", ""),
                    db.get_setting("cloud_token", ""),
                    ini_val,
                )
                set_busy(False)
                if not res.get("ok"):
                    toast(f"Guardado local, error nube: {res.get('error')}")
                    return
            toast("Ajustes guardados.")

        async def test_cloud_action(e):
            set_busy(True)
            res = await asyncio.to_thread(
                cloud_ping,
                (s_cloud_url.value or "").strip(),
                (s_cloud_token.value or "").strip(),
            )
            set_busy(False)
            toast(res.get("msg", "Conexión exitosa") if res.get("ok") else f"Error: {res.get('error')}")

        def show_guide_dialog(e):
            guide_text = (
                "1. En Google Drive, crea una Hoja de cálculo llamada 'Ahorros BD'.\n"
                "2. Menú Extensiones -> Apps Script.\n"
                "3. Pega el archivo 'google_apps_script_Code.gs' y cambia CLAVE_SECRETA.\n"
                "4. Implementar -> Nueva implementación -> Aplicación web -> Ejecutar como: Yo -> Acceso: Cualquier persona.\n"
                "5. Copia la URL /exec y pégala aquí con tu clave en ambos teléfonos."
            )
            dlg = ft.AlertDialog(
                title=ft.Text("Guía rápida Google Sync", color=pal["text"]),
                content=ft.Text(guide_text, color=pal["subtext"], size=13),
                actions=[ft.TextButton(content="Entendido", on_click=lambda _: page.pop_dialog())],
            )
            page.show_dialog(dlg)

        return [
            ft.Container(
                padding=ft.Padding.all(15),
                border_radius=ft.BorderRadius.all(14),
                bgcolor=pal["card"],
                border=ft.Border.all(1, pal["border"]),
                content=ft.Column(
                    spacing=10,
                    controls=[
                        ft.Text("Preferencias", size=18, weight=ft.FontWeight.BOLD, color=pal["text"]),
                        s_user,
                        s_inicial,
                        sw_theme,
                        sw_comma,
                    ],
                ),
            ),
            ft.Container(
                padding=ft.Padding.all(15),
                border_radius=ft.BorderRadius.all(14),
                bgcolor=pal["card"],
                border=ft.Border.all(1, pal["border"]),
                content=ft.Column(
                    spacing=10,
                    controls=[
                        ft.Row(
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            controls=[
                                ft.Text("Nube Compartida (Google)", size=18, weight=ft.FontWeight.BOLD, color=pal["text"]),
                                ft.TextButton(content="Ver guía", icon=ft.Icons.HELP_OUTLINE, on_click=show_guide_dialog),
                            ],
                        ),
                        sw_cloud,
                        s_cloud_url,
                        s_cloud_token,
                        ft.Row(
                            wrap=True,
                            spacing=8,
                            run_spacing=8,
                            controls=[
                                ft.Button(content="Guardar Ajustes", icon=ft.Icons.SAVE, on_click=save_settings_action),
                                ft.OutlinedButton(content="Probar conexión", icon=ft.Icons.WIFI_TETHERING, on_click=test_cloud_action),
                                ft.OutlinedButton(content="Sincronizar", icon=ft.Icons.SYNC, on_click=sync_cloud_action),
                            ],
                        ),
                    ],
                ),
            ),
        ]

    def render_view():
        pal = get_palette(state["is_dark"])
        if state["tab"] == 0:
            content_host.controls = build_home_view(pal)
        elif state["tab"] == 1:
            content_host.controls = build_form_view(pal)
        else:
            content_host.controls = build_settings_view(pal)
        page.update()

    def on_nav_change(e):
        idx = e.control.selected_index
        if idx == 1 and state["tab"] != 1:
            reset_form()
        state["tab"] = idx
        render_view()

    page.navigation_bar = ft.NavigationBar(
        selected_index=0,
        on_change=on_nav_change,
        destinations=[
            ft.NavigationBarDestination(icon=ft.Icons.ACCOUNT_BALANCE_WALLET_OUTLINED, selected_icon=ft.Icons.ACCOUNT_BALANCE_WALLET, label="Cajas"),
            ft.NavigationBarDestination(icon=ft.Icons.ADD_CIRCLE_OUTLINE, selected_icon=ft.Icons.ADD_CIRCLE, label="Nueva Caja"),
            ft.NavigationBarDestination(icon=ft.Icons.CLOUD_OUTLINED, selected_icon=ft.Icons.CLOUD, label="Nube / Ajustes"),
        ],
    )

    page.add(
        ft.SafeArea(
            expand=True,
            content=ft.Container(
                expand=True,
                padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                content=ft.Column(
                    expand=True,
                    spacing=6,
                    controls=[busy_bar, content_host],
                ),
            ),
        )
    )

    apply_theme()
    render_view()

    async def startup_tasks():
        res = await asyncio.to_thread(fetch_ve_rates)
        if res["bcv"] > 0:
            state["bcv"] = res["bcv"]
            db.set_setting("last_bcv", str(res["bcv"]))
        if res["paralelo"] > 0:
            state["paralelo"] = res["paralelo"]
            db.set_setting("last_paralelo", str(res["paralelo"]))
        if is_cloud_active():
            c_res = await asyncio.to_thread(
                cloud_pull,
                db.get_setting("cloud_url", ""),
                db.get_setting("cloud_token", ""),
            )
            if c_res.get("ok"):
                db.replace_all_from_cloud(
                    float(c_res.get("saldo_inicial_usd", 0)),
                    c_res.get("cajas", []),
                    c_res.get("movements", []),
                )
                s_inicial.value = str(c_res.get("saldo_inicial_usd", 0))
        render_view()

    page.run_task(startup_tasks)


if __name__ == "__main__":
    ft.run(main)
