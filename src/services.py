import os
import re
import sqlite3
import datetime
import uuid
import requests


def get_storage_dir() -> str:
    base = os.getenv("FLET_APP_STORAGE_DATA")
    if base:
        os.makedirs(base, exist_ok=True)
        return base
    fallback = os.path.dirname(os.path.abspath(__file__))
    os.makedirs(fallback, exist_ok=True)
    return fallback


def get_receipts_dir() -> str:
    path = os.path.join(get_storage_dir(), "comprobantes")
    os.makedirs(path, exist_ok=True)
    return path


def parse_number(value: str | float | int | None) -> float:
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return 0.0
    text = re.sub(r"[^\d,.\-]", "", text)
    if not text or text in ("-", ".", ","):
        return 0.0
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
    except ValueError:
        return 0.0


def format_copy_bs(amount: float, use_comma: bool = True) -> str:
    txt = f"{amount:.2f}"
    return txt.replace(".", ",") if use_comma else txt


def fetch_ve_rates() -> dict:
    bcv = 0.0
    paralelo = 0.0
    fuente = []

    try:
        r = requests.get("https://ve.dolarapi.com/v1/dolares", timeout=8)
        if r.ok:
            data = r.json()
            for item in data:
                f = str(item.get("fuente", "")).lower()
                prom = float(item.get("promedio") or 0)
                if f == "oficial" and prom > 0:
                    bcv = prom
                elif f == "paralelo" and prom > 0:
                    paralelo = prom
            if bcv > 0 or paralelo > 0:
                fuente.append("dolarapi")
    except Exception:
        pass

    if bcv <= 0:
        try:
            r = requests.get("https://rates.dolarvzla.com/bcv/current.json", timeout=8)
            if r.ok:
                d = r.json()
                usd = float(d.get("current", {}).get("usd") or d.get("usd") or 0)
                if usd > 0:
                    bcv = usd
                    fuente.append("dolarvzla")
        except Exception:
            pass

    if paralelo <= 0:
        try:
            r = requests.get("https://criptoya.com/api/binancep2p/USDT/VES/100", timeout=8)
            if r.ok:
                d = r.json()
                bid = float(d.get("bid") or d.get("totalBid") or d.get("ask") or 0)
                if bid > 0:
                    paralelo = bid
                    fuente.append("criptoya")
        except Exception:
            pass

    err = None
    if bcv <= 0 and paralelo <= 0:
        err = "No se pudieron obtener las tasas. Puedes escribir una tasa manual."
    return {
        "bcv": round(bcv, 2),
        "paralelo": round(paralelo, 2),
        "fuente": ", ".join(fuente) if fuente else "manual",
        "error": err,
    }


class LocalDB:
    def __init__(self):
        self.db_path = os.path.join(get_storage_dir(), "ahorros.db")
        self._init_db()

    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cajas (
                    id TEXT PRIMARY KEY,
                    titulo TEXT NOT NULL,
                    tipo TEXT NOT NULL DEFAULT 'Entrada',
                    fecha_compra TEXT NOT NULL,
                    fecha_entrega TEXT DEFAULT '',
                    estatus TEXT DEFAULT 'Pendiente',
                    registrado_por TEXT DEFAULT 'Yo',
                    updated_at TEXT DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS caja_movimientos (
                    id TEXT PRIMARY KEY,
                    caja_id TEXT NOT NULL,
                    clase TEXT NOT NULL DEFAULT 'Cargo',
                    fecha TEXT NOT NULL,
                    detalle TEXT DEFAULT '',
                    moneda_origen TEXT DEFAULT 'USD',
                    monto_usd REAL DEFAULT 0,
                    monto_bs REAL DEFAULT 0,
                    tasa REAL DEFAULT 0,
                    fuente_tasa TEXT DEFAULT 'USD Directo',
                    registrado_por TEXT DEFAULT 'Yo',
                    comprobante_url TEXT DEFAULT '',
                    comprobante_local TEXT DEFAULT '',
                    updated_at TEXT DEFAULT ''
                )
                """
            )
            defaults = {
                "theme_mode": "dark",
                "saldo_inicial_usd": "0.0",
                "cloud_enabled": "0",
                "cloud_url": "",
                "cloud_token": "",
                "user_name": "Yo",
                "copy_comma": "1",
                "last_bcv": "0.0",
                "last_paralelo": "0.0",
            }
            for k, v in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (k, v),
                )

    def get_setting(self, key: str, default: str = "") -> str:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str):
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                (key, str(value)),
            )

    def list_cajas_with_totals(self) -> list[dict]:
        with self._conn() as conn:
            cajas = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM cajas ORDER BY fecha_compra DESC, updated_at DESC"
                ).fetchall()
            ]
            movs = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM caja_movimientos ORDER BY fecha DESC, updated_at DESC"
                ).fetchall()
            ]

        movs_by_caja: dict[str, list[dict]] = {}
        for m in movs:
            movs_by_caja.setdefault(m["caja_id"], []).append(m)

        out = []
        for c in cajas:
            cmovs = movs_by_caja.get(c["id"], [])
            total_cargo = round(
                sum(float(m["monto_usd"] or 0) for m in cmovs if m["clase"] == "Cargo"),
                2,
            )
            total_abono_fisico = round(
                sum(
                    float(m["monto_usd"] or 0)
                    for m in cmovs
                    if m["clase"] == "Abono" and m["moneda_origen"] == "USD"
                ),
                2,
            )
            total_abono_bs_eq = round(
                sum(
                    float(m["monto_usd"] or 0)
                    for m in cmovs
                    if m["clase"] == "Abono" and m["moneda_origen"] == "VES"
                ),
                2,
            )
            total_abono = round(total_abono_fisico + total_abono_bs_eq, 2)
            faltante = round(max(total_cargo - total_abono, 0.0), 2)
            estatus = "Entregado" if (total_cargo > 0 and faltante <= 0.009) else "Pendiente"
            c["movimientos"] = cmovs
            c["total_cargo"] = total_cargo
            c["total_abono"] = total_abono
            c["total_abono_fisico"] = total_abono_fisico
            c["total_abono_bs_eq"] = total_abono_bs_eq
            c["faltante"] = faltante
            c["estatus"] = estatus
            out.append(c)
        return out

    def get_caja_by_id(self, caja_id: str) -> dict | None:
        for c in self.list_cajas_with_totals():
            if c["id"] == caja_id:
                return c
        return None

    def upsert_caja(self, c: dict):
        now_iso = datetime.datetime.now().isoformat(timespec="seconds")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO cajas (
                    id, titulo, tipo, fecha_compra, fecha_entrega,
                    estatus, registrado_por, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    c["id"],
                    c["titulo"],
                    c.get("tipo", "Entrada"),
                    c.get("fecha_compra", datetime.date.today().strftime("%Y-%m-%d")),
                    c.get("fecha_entrega", ""),
                    c.get("estatus", "Pendiente"),
                    c.get("registrado_por", "Yo"),
                    c.get("updated_at") or now_iso,
                ),
            )

    def upsert_mov(self, m: dict):
        now_iso = datetime.datetime.now().isoformat(timespec="seconds")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO caja_movimientos (
                    id, caja_id, clase, fecha, detalle, moneda_origen,
                    monto_usd, monto_bs, tasa, fuente_tasa,
                    registrado_por, comprobante_url, comprobante_local, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    m["id"],
                    m["caja_id"],
                    m.get("clase", "Cargo"),
                    m.get("fecha", datetime.date.today().strftime("%Y-%m-%d")),
                    m.get("detalle", ""),
                    m.get("moneda_origen", "USD"),
                    float(m.get("monto_usd", 0)),
                    float(m.get("monto_bs", 0)),
                    float(m.get("tasa", 0)),
                    m.get("fuente_tasa", "USD Directo"),
                    m.get("registrado_por", "Yo"),
                    m.get("comprobante_url", ""),
                    m.get("comprobante_local", ""),
                    m.get("updated_at") or now_iso,
                ),
            )

    def recalculate_and_sync_caja_status(self, caja_id: str, close_date: str = "") -> dict | None:
        c = self.get_caja_by_id(caja_id)
        if not c:
            return None
        new_status = "Entregado" if (c["total_cargo"] > 0 and c["faltante"] <= 0.009) else "Pendiente"
        fecha_ent = c.get("fecha_entrega", "")
        if new_status == "Entregado" and not fecha_ent:
            fecha_ent = close_date or datetime.date.today().strftime("%Y-%m-%d")
        elif new_status == "Pendiente":
            fecha_ent = ""
        updated = {
            "id": c["id"],
            "titulo": c["titulo"],
            "tipo": c["tipo"],
            "fecha_compra": c["fecha_compra"],
            "fecha_entrega": fecha_ent,
            "estatus": new_status,
            "registrado_por": c["registrado_por"],
            "updated_at": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        self.upsert_caja(updated)
        return updated

    def delete_mov(self, mov_id: str):
        with self._conn() as conn:
            conn.execute("DELETE FROM caja_movimientos WHERE id = ?", (mov_id,))

    def delete_caja(self, caja_id: str):
        with self._conn() as conn:
            conn.execute("DELETE FROM caja_movimientos WHERE caja_id = ?", (caja_id,))
            conn.execute("DELETE FROM cajas WHERE id = ?", (caja_id,))

    def replace_all_from_cloud(self, saldo_inicial_usd: float, cajas: list[dict], movs: list[dict]):
        with self._conn() as conn:
            existing_locals = {
                r["id"]: r["comprobante_local"]
                for r in conn.execute("SELECT id, comprobante_local FROM caja_movimientos").fetchall()
            }
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('saldo_inicial_usd', ?)",
                (str(float(saldo_inicial_usd)),),
            )
            conn.execute("DELETE FROM caja_movimientos")
            conn.execute("DELETE FROM cajas")
            for c in cajas:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO cajas (
                        id, titulo, tipo, fecha_compra, fecha_entrega,
                        estatus, registrado_por, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        c["id"],
                        c.get("titulo", ""),
                        c.get("tipo", "Entrada"),
                        c.get("fecha_compra", ""),
                        c.get("fecha_entrega", ""),
                        c.get("estatus", "Pendiente"),
                        c.get("registrado_por", "Yo"),
                        c.get("updated_at", ""),
                    ),
                )
            for m in movs:
                local_path = existing_locals.get(m["id"], "")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO caja_movimientos (
                        id, caja_id, clase, fecha, detalle, moneda_origen,
                        monto_usd, monto_bs, tasa, fuente_tasa,
                        registrado_por, comprobante_url, comprobante_local, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        m["id"],
                        m.get("caja_id", ""),
                        m.get("clase", "Cargo"),
                        m.get("fecha", ""),
                        m.get("detalle", ""),
                        m.get("moneda_origen", "USD"),
                        float(m.get("monto_usd", 0)),
                        float(m.get("monto_bs", 0)),
                        float(m.get("tasa", 0)),
                        m.get("fuente_tasa", "USD Directo"),
                        m.get("registrado_por", "Yo"),
                        m.get("comprobante_url", ""),
                        local_path,
                        m.get("updated_at", ""),
                    ),
                )


def _cloud_post(url: str, payload: dict) -> dict:
    if not url or not url.startswith("http"):
        return {"ok": False, "error": "URL de Google Apps Script invalida"}
    try:
        resp = requests.post(url.strip(), json=payload, timeout=30)
        if not resp.ok:
            return {"ok": False, "error": f"HTTP {resp.status_code}"}
        return resp.json()
    except Exception as ex:
        return {"ok": False, "error": str(ex)}


def cloud_ping(url: str, token: str) -> dict:
    return _cloud_post(url, {"action": "ping", "token": token})


def cloud_pull(url: str, token: str) -> dict:
    return _cloud_post(url, {"action": "get_all", "token": token})


def cloud_set_initial(url: str, token: str, saldo_inicial_usd: float) -> dict:
    return _cloud_post(
        url,
        {
            "action": "set_initial",
            "token": token,
            "saldo_inicial_usd": float(saldo_inicial_usd),
        },
    )


def cloud_upsert_mov(
    url: str,
    token: str,
    movement: dict,
    caja: dict | None = None,
    receipt_b64: str = "",
    receipt_name: str = "",
    receipt_mime: str = "image/jpeg",
) -> dict:
    payload = {
        "action": "upsert_mov",
        "token": token,
        "movement": movement,
    }
    if caja:
        payload["caja"] = caja
    if receipt_b64:
        payload["receipt_b64"] = receipt_b64
        payload["receipt_name"] = receipt_name
        payload["receipt_mime"] = receipt_mime
    return _cloud_post(url, payload)


def cloud_delete_mov(url: str, token: str, mov_id: str, caja: dict | None = None) -> dict:
    payload = {"action": "delete_mov", "token": token, "id": mov_id}
    if caja:
        payload["caja"] = caja
    return _cloud_post(url, payload)


def cloud_delete_caja(url: str, token: str, caja_id: str) -> dict:
    return _cloud_post(url, {"action": "delete_caja", "token": token, "id": caja_id})