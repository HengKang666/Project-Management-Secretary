# -*- coding: utf-8 -*-
"""file 连接器：固定目录 data/office_import/<source_code>/ 下的 xlsx/csv。"""
from __future__ import annotations

import csv
import datetime as dt
import os
import re
import time
from decimal import Decimal
from pathlib import Path

from app.office.connectors.base import (
    SAFE_NAME_RE,
    ConnectorError,
    guess_role,
    guess_sensitive,
    save_draft_dataset,
)

_FILE_SUFFIXES = ('.csv', '.xlsx')
_BAD_FILE_RE = re.compile(r'[\\/:*?"<>|]')


def _root() -> Path:
    env = (os.environ.get('OFFICE_IMPORT_DIR') or '').strip()
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[3] / 'data' / 'office_import'


def _source_dir(source: dict) -> Path:
    code = str(source.get('code') or '').strip()
    if not SAFE_NAME_RE.match(code):
        raise ConnectorError(400, 'BAD_SOURCE_CODE',
                             '数据源代码只能是字母/数字/下划线（不能用于目录穿越）')
    root = _root().resolve()
    base = root / code
    subdir = str((source.get('config') or {}).get('subdir') or '').strip().strip('/\\')
    if subdir:
        parts = [p for p in re.split(r'[\\/]+', subdir) if p]
        if not parts or any(p in ('.', '..') or not SAFE_NAME_RE.match(p) for p in parts):
            raise ConnectorError(400, 'BAD_FILE_SUBDIR',
                                 '文件子目录不合法（只允许字母/数字/下划线）')
        base = base.joinpath(*parts)
    resolved = base.resolve()
    if resolved != root and root not in resolved.parents:
        raise ConnectorError(400, 'BAD_FILE_SUBDIR', '文件目录越界')
    return resolved


def _list_files(base: Path, only=None) -> list[Path]:
    if not base.exists() or not base.is_dir():
        raise ConnectorError(400, 'FILE_DIR_MISSING',
                             '文件目录不存在：data/office_import/<source_code>/（请先放入 csv/xlsx）')
    files = []
    allow = None
    if only:
        allow = {str(x) for x in (only if isinstance(only, list) else [only])}
    for p in sorted(base.iterdir(), key=lambda x: x.name):
        if not p.is_file() or p.suffix.lower() not in _FILE_SUFFIXES:
            continue
        if allow is not None and p.name not in allow:
            continue
        files.append(p)
    return files


def _safe_file(base: Path, filename: str) -> Path:
    name = str(filename or '').strip()
    if not name or _BAD_FILE_RE.search(name) or name in ('.', '..'):
        raise ConnectorError(400, 'BAD_FILE_LOCATOR', '文件名不合法')
    path = (base / name).resolve()
    if base.resolve() not in path.parents:
        raise ConnectorError(400, 'BAD_FILE_LOCATOR', '文件路径越界')
    if not path.is_file():
        raise ConnectorError(400, 'FILE_NOT_FOUND', '文件不存在：%s' % name)
    return path


def _cell(value):
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _read_csv(path: Path):
    raw = path.read_bytes()
    text = None
    for enc in ('utf-8-sig', 'gbk'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ConnectorError(400, 'BAD_FILE_ENCODING', 'CSV 编码无法识别（需 UTF-8 或 GBK）')
    rows = list(csv.reader(text.splitlines()))
    if not rows:
        return [], []
    headers = [str(h or '').strip() for h in rows[0]]
    return headers, rows[1:]


def _xlsx_headers(path: Path):
    from openpyxl import load_workbook

    wb = load_workbook(filename=str(path), read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            it = ws.iter_rows(values_only=True)
            first = None
            for row in it:
                if row and any(v is not None and str(v).strip() != '' for v in row):
                    first = row
                    break
            if first is None:
                continue
            yield ws.title, [str(h or '').strip() for h in first]
    finally:
        wb.close()


def _read_xlsx(path: Path, sheet: str | None):
    from openpyxl import load_workbook

    wb = load_workbook(filename=str(path), read_only=True, data_only=True)
    try:
        if sheet and sheet in wb.sheetnames:
            ws = wb[sheet]
        elif sheet:
            raise ConnectorError(400, 'BAD_FILE_LOCATOR', '工作表不存在：%s' % sheet)
        else:
            ws = wb.worksheets[0]
        rows = []
        for row in ws.iter_rows(values_only=True):
            rows.append(list(row))
    finally:
        wb.close()
    if not rows:
        return [], []
    headers = [str(h or '').strip() for h in rows[0]]
    return headers, rows[1:]


def _field_rows(headers: list[str]) -> list[dict]:
    out = []
    seen: dict[str, int] = {}
    sort_no = 0
    for raw in headers:
        name = str(raw or '').strip()
        if not name:
            continue
        base = name[:120]
        count = seen.get(base, 0) + 1
        seen[base] = count
        sname = base if count == 1 else '%s_%d' % (base[:115], count)
        sens = guess_sensitive(sname)
        out.append({
            'source_name': sname, 'display_name': base, 'dtype': 'text',
            'semantic_role': guess_role(sname, 'text', False),
            'nullable': True, 'sensitive_level': sens[0] if sens else 'secret',
            'mask_rule': sens[1] if sens else 'hide', 'sort_no': sort_no,
        })
        sort_no += 1
    return out


def test_connection(source: dict, login: str | None = None) -> dict:
    started = time.perf_counter()
    try:
        files = _list_files(_source_dir(source))
        if not files:
            ok, message = False, '文件目录可读，但没有 csv/xlsx 文件'
        else:
            ok, message = True, '文件目录可读，发现 %d 个表格文件' % len(files)
    except ConnectorError as exc:
        ok, message = False, exc.message
    except Exception as exc:                            # noqa: BLE001
        ok, message = False, str(exc)[:300]
    return {
        'ok': ok, 'message': message,
        'elapsed_ms': int((time.perf_counter() - started) * 1000), 'warning': '',
    }


def introspect(source: dict, login: str | None = None) -> dict:
    base = _source_dir(source)
    files = _list_files(base, only=(source.get('config') or {}).get('files'))
    if not files:
        raise ConnectorError(400, 'FILE_DIR_MISSING', '文件目录下没有可读的 csv/xlsx 文件')
    bundles = []
    for path in files:
        if path.suffix.lower() == '.csv':
            headers, _ = _read_csv(path)
            sheets = [('', headers)]
            code_suffix = path.stem
        else:
            sheets = list(_xlsx_headers(path))
            code_suffix = path.stem
            if len(sheets) > 1:
                code_suffix = '%s_%s' % (path.stem, '')
        for sheet, headers in sheets:
            if not headers:
                continue
            fields = _field_rows(headers)
            locator = {'file': path.name, 'sheet': sheet}
            base_code = '%s_%s' % (source.get('code') or 'ds', code_suffix)
            if sheet:
                base_code = '%s_%s' % (base_code, sheet)
            ds = save_draft_dataset(
                source, base_code, '%s / %s' % (path.name, sheet or 'csv'), 'file_sheet',
                locator, {}, fields, owner_login=str(source.get('owner_login') or ''))
            bundles.append(ds)
    return {
        'datasets': bundles,
        'created': sum(1 for b in bundles if b.get('created')),
        'existing': sum(1 for b in bundles if not b.get('created')),
        'warning': '',
    }


def _load_rows(source: dict, dataset: dict):
    base = _source_dir(source)
    locator = dict(dataset.get('locator') or {})
    path = _safe_file(base, locator.get('file'))
    if path.suffix.lower() == '.csv':
        headers, raw_rows = _read_csv(path)
    else:
        headers, raw_rows = _read_xlsx(path, locator.get('sheet') or None)
    names = []
    for h in headers:
        names.append(str(h or '').strip())
    rows = []
    for raw in raw_rows:
        if not raw or all(v is None or str(v).strip() == '' for v in raw):
            continue
        row = {}
        for i, name in enumerate(names):
            if not name:
                continue
            row[name] = _cell(raw[i]) if i < len(raw) else None
        rows.append(row)
    columns = [n for n in names if n]
    return columns, rows


def sample_rows(source: dict, dataset: dict, fields: list[dict], limit: int = 20,
                login: str | None = None) -> dict:
    limit = max(1, min(int(limit or 20), 100))
    try:
        columns, rows = _load_rows(source, dataset)
    except ConnectorError:
        raise
    except Exception as exc:                            # noqa: BLE001
        raise ConnectorError(400, 'BAD_FILE_CONTENT', '读取文件失败：%s' % str(exc)[:300])
    if fields:
        allow = {str(f.get('source_name')) for f in fields}
        columns = [c for c in columns if c in allow]
        rows = [{k: r.get(k) for k in columns} for r in rows]
    rows = rows[:limit]
    return {'columns': columns, 'rows': rows, 'row_count': len(rows)}
