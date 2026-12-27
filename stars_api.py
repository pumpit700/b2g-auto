"""Public dashboard projection and device-authorized updates to sheet 5."""
import base64
import datetime as dt
import hashlib
import json
import os
import threading
import time
import uuid

import google.auth
import gspread
import pandas as pd
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from flask import Flask, abort, jsonify, request
from google.auth import impersonated_credentials

import scan_g2b_sheet as dashboard

SOURCES = dashboard.FINAL_SHEET_ORDER[:3]
MATCH, FAVORITES = dashboard.FINAL_SHEET_ORDER[3:5]
COLUMNS = dashboard.FAV_COLS


class Conflict(Exception):
    pass


def cells(grid):
    """Read values and embedded hyperlinks from the same Sheets snapshot."""
    rows = grid.get("rowData", [])
    if not rows:
        raise Conflict
    headers = [cell.get("formattedValue", "") for cell in rows[0].get("values", [])]
    while headers and not headers[-1]:
        headers.pop()
    if not headers or len(set(headers)) != len(headers):
        raise Conflict
    records = []
    for row in rows[1:]:
        record = dict.fromkeys(headers, "")
        for key, cell in zip(headers, row.get("values", [])):
            value = cell.get("formattedValue", "")
            if "링크" in key:
                value = cell.get("hyperlink") or value
            if key in ("예산금액", "배정예산액", "추정가격", "예산/추정가격"):
                digits = value.replace(",", "")
                if digits.isdigit():
                    value = int(digits)
            record[key] = value
        records.append(record)
    return headers, records


class SheetStore:
    def __init__(self, book):
        self.book = book

    def read(self, title):
        doc = self.book.fetch_sheet_metadata(params={
            "ranges": [f"'{title}'"],
            "fields": "namedRanges(name,namedRangeId),sheets(properties(sheetId,title,gridProperties(rowCount)),data(rowData(values(formattedValue,hyperlink))))",
        })
        sheet, = doc["sheets"]
        props = sheet["properties"]
        if props["title"] != title:
            raise Conflict
        version = next((r["namedRangeId"] for r in doc.get("namedRanges", [])
                        if r["name"] == dashboard.STAR_VERSION), "")
        headers, rows = cells(sheet["data"][0])
        if title == FAVORITES and headers != COLUMNS:
            raise Conflict
        return version, props, rows

    def source(self, uid):
        name = SOURCES[int(uid[0]) - 1]
        rows = self.read(name)[2]
        match = [r for r in rows if dashboard.star_id(name, r) == uid]
        if not match:
            match = [r for r in self.read(MATCH)[2]
                     if r.get("현재단계") == name.split(". ", 1)[1] and dashboard.star_id(name, r) == uid]
        if len(match) != 1:
            raise Conflict
        record = dashboard.favorite_source_data(match[0], name)
        if not record["사업명"]:
            raise Conflict
        record.update({"발굴 등록": True, "발굴 진행상태": "확인중",
                       "발굴 등록일": dt.datetime.now(dashboard.KST).strftime("%Y-%m-%d %H:%M")})
        return record

    def change(self, uid, active, expected):
        version, props, records = self.read(FAVORITES)
        found = [i for i, r in enumerate(records, 1) if dashboard.star_id(r.get("원본시트"), r) == uid]
        if len(found) > 1 or version != expected:
            raise Conflict
        if bool(found and dashboard.is_checked_fav(records[found[0]-1]["발굴 등록"])) == active:
            return
        sid = props["sheetId"]
        # The batch is atomic: a concurrent write invalidates the old named range ID.
        # On first use, duplicate range names also cause the entire batch to fail.
        requests = []
        if version:
            requests.append({"deleteNamedRange": {"namedRangeId": version}})
        requests.append({"addNamedRange": {"namedRange": {
            "name": dashboard.STAR_VERSION, "namedRangeId": uuid.uuid4().hex,
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1,
                      "startColumnIndex": 0, "endColumnIndex": 1}}}})
        if found:
            index = found[0]
            values = [{"userEnteredValue": {"boolValue": active}}]
        else:
            record = self.source(uid)
            index = len(records) + 1
            if index >= props["gridProperties"]["rowCount"]:
                requests.append({"appendDimension": {"sheetId": sid, "dimension": "ROWS", "length": 1}})
            values = [{"userEnteredValue": {"boolValue": True}}]
            for key in COLUMNS[1:]:
                # Never interpret imported notice text as a formula.
                value = record[key]
                field = {"numberValue": value} if isinstance(value, int) else {"stringValue": str(value)}
                values.append({"userEnteredValue": field})
            for col, condition in enumerate([
                {"type": "BOOLEAN"},
                {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in dashboard.STATUS_OPTIONS]},
            ]):
                requests.append({"setDataValidation": {
                    "range": {"sheetId": sid, "startRowIndex": index, "endRowIndex": index+1,
                              "startColumnIndex": col, "endColumnIndex": col+1},
                    "rule": {"condition": condition, "showCustomUi": True, "strict": col == 0}}})
        requests.append({"updateCells": {"start": {"sheetId": sid, "rowIndex": index, "columnIndex": 0},
                                         "rows": [{"values": values}], "fields": "userEnteredValue"}})
        try:
            self.book.batch_update({"requests": requests})
        except gspread.exceptions.APIError as exc:
            if exc.response.status_code == 400 and self.read(FAVORITES)[0] != version:
                raise Conflict from exc
            raise


def projection(records):
    frame = pd.DataFrame(dashboard.live_favorites(records), columns=COLUMNS).fillna("")
    return dashboard.generate_html_dashboard({FAVORITES: frame}, "", dashboard_state={}, koica_state={}, fragments=True)


def create_app(store=None):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 4096
    origin = os.environ["STAR_ORIGIN"]
    public_key, fingerprint = None, ""
    if os.environ.get("STAR_PUBLIC_KEY"):
        public_bytes = base64.b64decode(os.environ["STAR_PUBLIC_KEY"], validate=True)
        public_key = serialization.load_der_public_key(public_bytes)
        if not isinstance(public_key, ec.EllipticCurvePublicKey) or not isinstance(public_key.curve, ec.SECP256R1):
            raise ValueError("Expected a P-256 device public key")
        fingerprint = hashlib.sha256(public_bytes).hexdigest()
    if store is None:
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        writer = os.environ.get("STAR_WRITER_ACCOUNT")
        if writer:
            source, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            creds = impersonated_credentials.Credentials(
                source_credentials=source, target_principal=writer, target_scopes=scopes)
        else:
            creds, _ = google.auth.default(scopes=scopes)
        client = gspread.authorize(creds)
        client.set_timeout(12)
        store = SheetStore(client.open_by_key(os.environ["STAR_SHEET_ID"]))
    lock = threading.Lock()
    snapshot, tag, expires = None, "", 0

    @app.after_request
    def cors(response):
        response.headers.update({"Access-Control-Allow-Origin": origin,
                                 "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                                 "Access-Control-Allow-Headers": "Content-Type, If-None-Match",
                                 "Access-Control-Expose-Headers": "ETag",
                                 "Access-Control-Max-Age": "600", "Cache-Control": "no-store"})
        return response

    def verify():
        if public_key is None or request.headers.get("Origin") != origin:
            abort(403)
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("message"), str):
            abort(403)
        try:
            raw = base64.b64decode(data["signature"], validate=True)
            if len(raw) != 64:
                abort(403)
            signature = utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
            public_key.verify(signature, data["message"].encode(), ec.ECDSA(hashes.SHA256()))
            change = json.loads(data["message"])
            if (not isinstance(change, dict) or change["origin"] != origin
                    or abs(time.time() - int(change["time"])) > 90
                    or not isinstance(change["active"], bool) or not isinstance(change["version"], str)
                    or not isinstance(change["id"], str) or change["id"][:2] not in ("1:", "2:", "3:")
                    or not 2 < len(change["id"]) <= 150):
                abort(403)
        except (KeyError, TypeError, ValueError, InvalidSignature, OverflowError):
            abort(403)
        return change

    @app.route("/stars", methods=["GET", "POST"])
    def stars():
        nonlocal snapshot, tag, expires
        change = verify() if request.method == "POST" else None
        with lock:
            try:
                if change:
                    expires = 0
                    store.change(change["id"], change["active"], change["version"])
                if time.monotonic() >= expires:
                    version, _, rows = store.read(FAVORITES)
                    day = dt.datetime.now(dashboard.KST).date().isoformat()
                    new_tag = hashlib.sha256(json.dumps([day, fingerprint, version, rows]).encode()).hexdigest()
                    if tag != new_tag:
                        snapshot = dict(projection(rows), device=fingerprint, version=version)
                        tag = new_tag
                    expires = time.monotonic() + 5
                if not change and request.if_none_match.contains(tag):
                    return "", 304
                response = jsonify(snapshot)
                response.set_etag(tag)
                return response
            except Conflict:
                return jsonify(error="refresh"), 409
            except Exception as exc:
                app.logger.error("Stars unavailable: %s", type(exc).__name__)
                return jsonify(error="unavailable"), 503

    return app
