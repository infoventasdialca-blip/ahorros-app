// === CONFIGURA TU CLAVE SECRETA AQUI ===
const CLAVE_SECRETA = "ANF.24614075*";
const NOMBRE_CARPETA_DRIVE = "Ahorros_Comprobantes";

function doGet(e) {
  return jsonResp({ ok: true, service: "Ahorros Cajas Sync Activo" });
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  lock.waitLock(15000);
  try {
    const body = JSON.parse(e.postData.contents || "{}");
    if (body.token !== CLAVE_SECRETA) {
      return jsonResp({ ok: false, error: "Clave secreta incorrecta" });
    }

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const cajaSheet = getOrCreateCajasSheet_(ss);
    const movSheet = getOrCreateMovSheet_(ss);
    const cfgSheet = getOrCreateCfgSheet_(ss);
    const action = body.action || "";

    if (action === "ping") {
      return jsonResp({ ok: true, msg: "Conexion exitosa con Google Sheets y Drive" });
    }

    if (action === "get_all") {
      return jsonResp({
        ok: true,
        saldo_inicial_usd: getInitialBalance_(cfgSheet),
        cajas: readAllCajas_(cajaSheet),
        movements: readAllMovements_(movSheet),
      });
    }

    if (action === "set_initial") {
      const val = Number(body.saldo_inicial_usd || 0);
      setInitialBalance_(cfgSheet, val);
      return jsonResp({ ok: true, saldo_inicial_usd: val });
    }

    if (action === "upsert_caja") {
      const c = body.caja || {};
      if (!c.id) return jsonResp({ ok: false, error: "Falta ID de la caja" });
      upsertCajaRow_(cajaSheet, c);
      return jsonResp({ ok: true });
    }

    if (action === "upsert_mov") {
      const m = body.movement || {};
      if (!m.id || !m.caja_id) return jsonResp({ ok: false, error: "Falta ID o caja_id" });

      let receiptUrl = m.comprobante_url || "";
      if (body.receipt_b64) {
        receiptUrl = saveReceiptToDrive_(
          body.receipt_b64,
          body.receipt_name || ("comprobante_" + m.id + ".jpg"),
          body.receipt_mime || "image/jpeg"
        );
      }
      m.comprobante_url = receiptUrl;
      upsertMovRow_(movSheet, m);

      if (body.caja) {
        upsertCajaRow_(cajaSheet, body.caja);
      }
      return jsonResp({ ok: true, comprobante_url: receiptUrl });
    }

    if (action === "delete_mov") {
      const rowIdx = findRowById_(movSheet, String(body.id || ""));
      if (rowIdx > 0) movSheet.deleteRow(rowIdx);
      if (body.caja) {
        upsertCajaRow_(cajaSheet, body.caja);
      }
      return jsonResp({ ok: true });
    }

    if (action === "delete_caja") {
      const cajaId = String(body.id || "");
      const rowIdx = findRowById_(cajaSheet, cajaId);
      if (rowIdx > 0) cajaSheet.deleteRow(rowIdx);
      deleteMovementsByCajaId_(movSheet, cajaId);
      return jsonResp({ ok: true });
    }

    return jsonResp({ ok: false, error: "Accion no soportada" });
  } catch (err) {
    return jsonResp({ ok: false, error: String(err) });
  } finally {
    lock.releaseLock();
  }
}

function jsonResp(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function getOrCreateCajasSheet_(ss) {
  let sh = ss.getSheetByName("Cajas");
  if (!sh) {
    sh = ss.insertSheet("Cajas");
    sh.appendRow([
      "id", "titulo", "tipo", "fecha_compra", "fecha_entrega",
      "estatus", "registrado_por", "updated_at"
    ]);
    sh.setFrozenRows(1);
  }
  return sh;
}

function getOrCreateMovSheet_(ss) {
  let sh = ss.getSheetByName("Movimientos");
  if (!sh) {
    sh = ss.insertSheet("Movimientos");
    sh.appendRow([
      "id", "caja_id", "clase", "fecha", "detalle", "moneda_origen",
      "monto_usd", "monto_bs", "tasa", "fuente_tasa",
      "registrado_por", "comprobante_url", "updated_at"
    ]);
    sh.setFrozenRows(1);
  } else {
    const firstHeader = String(sh.getRange(1, 2).getValue() || "");
    if (firstHeader !== "caja_id") {
      sh.setName("Movimientos_Old_" + Date.now());
      sh = ss.insertSheet("Movimientos");
      sh.appendRow([
        "id", "caja_id", "clase", "fecha", "detalle", "moneda_origen",
        "monto_usd", "monto_bs", "tasa", "fuente_tasa",
        "registrado_por", "comprobante_url", "updated_at"
      ]);
      sh.setFrozenRows(1);
    }
  }
  return sh;
}

function getOrCreateCfgSheet_(ss) {
  let sh = ss.getSheetByName("Config");
  if (!sh) {
    sh = ss.insertSheet("Config");
    sh.appendRow(["clave", "valor"]);
    sh.appendRow(["saldo_inicial_usd", 0]);
  }
  return sh;
}

function getInitialBalance_(cfgSheet) {
  const data = cfgSheet.getDataRange().getValues();
  for (let i = 1; i < data.length; i++) {
    if (String(data[i][0]) === "saldo_inicial_usd") {
      return Number(data[i][1] || 0);
    }
  }
  return 0;
}

function setInitialBalance_(cfgSheet, val) {
  const data = cfgSheet.getDataRange().getValues();
  for (let i = 1; i < data.length; i++) {
    if (String(data[i][0]) === "saldo_inicial_usd") {
      cfgSheet.getRange(i + 1, 2).setValue(val);
      return;
    }
  }
  cfgSheet.appendRow(["saldo_inicial_usd", val]);
}

function findRowById_(sheet, id) {
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return -1;
  const ids = sheet.getRange(2, 1, lastRow - 1, 1).getValues();
  for (let i = 0; i < ids.length; i++) {
    if (String(ids[i][0]) === id) return i + 2;
  }
  return -1;
}

function upsertCajaRow_(sheet, c) {
  const rowValues = [
    String(c.id),
    String(c.titulo || ""),
    String(c.tipo || "Entrada"),
    String(c.fecha_compra || ""),
    String(c.fecha_entrega || ""),
    String(c.estatus || "Pendiente"),
    String(c.registrado_por || "Yo"),
    String(c.updated_at || new Date().toISOString()),
  ];
  const rowIdx = findRowById_(sheet, String(c.id));
  if (rowIdx > 0) {
    sheet.getRange(rowIdx, 1, 1, rowValues.length).setValues([rowValues]);
  } else {
    sheet.appendRow(rowValues);
  }
}

function upsertMovRow_(sheet, m) {
  const rowValues = [
    String(m.id),
    String(m.caja_id),
    String(m.clase || "Cargo"),
    String(m.fecha || ""),
    String(m.detalle || ""),
    String(m.moneda_origen || "USD"),
    Number(m.monto_usd || 0),
    Number(m.monto_bs || 0),
    Number(m.tasa || 0),
    String(m.fuente_tasa || "USD Directo"),
    String(m.registrado_por || "Yo"),
    String(m.comprobante_url || ""),
    String(m.updated_at || new Date().toISOString()),
  ];
  const rowIdx = findRowById_(sheet, String(m.id));
  if (rowIdx > 0) {
    sheet.getRange(rowIdx, 1, 1, rowValues.length).setValues([rowValues]);
  } else {
    sheet.appendRow(rowValues);
  }
}

function deleteMovementsByCajaId_(sheet, cajaId) {
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return;
  const vals = sheet.getRange(2, 2, lastRow - 1, 1).getValues();
  for (let i = vals.length - 1; i >= 0; i--) {
    if (String(vals[i][0]) === cajaId) {
      sheet.deleteRow(i + 2);
    }
  }
}

function formatDateCell_(val) {
  if (val instanceof Date) {
    return Utilities.formatDate(val, Session.getScriptTimeZone(), "yyyy-MM-dd");
  }
  return String(val || "");
}

function readAllCajas_(sheet) {
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return [];
  const rows = sheet.getRange(2, 1, lastRow - 1, 8).getValues();
  const out = [];
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    if (!r[0]) continue;
    out.push({
      id: String(r[0]),
      titulo: String(r[1] || ""),
      tipo: String(r[2] || "Entrada"),
      fecha_compra: formatDateCell_(r[3]),
      fecha_entrega: formatDateCell_(r[4]),
      estatus: String(r[5] || "Pendiente"),
      registrado_por: String(r[6] || "Yo"),
      updated_at: String(r[7] || ""),
    });
  }
  return out;
}

function readAllMovements_(sheet) {
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return [];
  const rows = sheet.getRange(2, 1, lastRow - 1, 13).getValues();
  const out = [];
  for (let i = 0; i < rows.length; i++) {
    const r = rows[i];
    if (!r[0]) continue;
    out.push({
      id: String(r[0]),
      caja_id: String(r[1] || ""),
      clase: String(r[2] || "Cargo"),
      fecha: formatDateCell_(r[3]),
      detalle: String(r[4] || ""),
      moneda_origen: String(r[5] || "USD"),
      monto_usd: Number(r[6] || 0),
      monto_bs: Number(r[7] || 0),
      tasa: Number(r[8] || 0),
      fuente_tasa: String(r[9] || "USD Directo"),
      registrado_por: String(r[10] || "Yo"),
      comprobante_url: String(r[11] || ""),
      updated_at: String(r[12] || ""),
    });
  }
  return out;
}

function saveReceiptToDrive_(b64, filename, mime) {
  const folders = DriveApp.getFoldersByName(NOMBRE_CARPETA_DRIVE);
  const folder = folders.hasNext() ? folders.next() : DriveApp.createFolder(NOMBRE_CARPETA_DRIVE);
  const bytes = Utilities.base64Decode(b64);
  const blob = Utilities.newBlob(bytes, mime, filename);
  const file = folder.createFile(blob);
  file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
  return "https://lh3.googleusercontent.com/d/" + file.getId();
}