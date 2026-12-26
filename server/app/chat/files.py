# -*- coding: utf-8 -*-
"""聊天附件上传：转发随州文件服务（W99）。

不新造存储：`POST {SUIZHOU_BASE_URL}/api/support/file/upload`（multipart file + folder）
→ `{fileId, fileType, fileName, fileUrl, fileSize}`。

随州这组接口要登录态，所以调用方可以把随州 token 传进来（请求头 `X-Suizhou-Token`）；
没传或随州说没登录 → **503 明确报错**，不是 500。
"""
from __future__ import annotations

import json

import os

import httpx

from app.core.config import settings

UPLOAD_PATH = '/api/support/file/upload'
FOLDER = '1'          # 随州 FileFolderTypeEnum：1=通用（common）
TIMEOUT = 45.0        # 随州存储层自己会等 ~20s 才回错误，太短就只剩「超时」看不到真原因

# ── W127：扩展名白名单 + 魔数校验（借鉴 talkchatai file_service.py）──────────
# 随州那边的白名单不含 text/plain，所以这里也不放 txt/md；csv 是允许的。
ALLOWED_EXT = {
    '.png', '.jpg', '.jpeg', '.gif', '.bmp', '.webp',
    '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
    '.csv', '.json', '.zip', '.7z', '.rar',
    '.mp3', '.m4a', '.wav', '.mp4', '.mov', '.webm',
}
# 文件头签名：防止只改扩展名就上传别的东西
MAGIC = {
    '.png': [b'\x89PNG'],
    '.jpg': [b'\xff\xd8\xff'],
    '.jpeg': [b'\xff\xd8\xff'],
    '.gif': [b'GIF87a', b'GIF89a'],
    '.bmp': [b'BM'],
    '.webp': [b'RIFF'],
    '.pdf': [b'%PDF'],
    '.zip': [b'PK\x03\x04', b'PK\x05\x06'],
    '.docx': [b'PK\x03\x04'],
    '.xlsx': [b'PK\x03\x04'],
    '.pptx': [b'PK\x03\x04'],
    '.doc': [b'\xd0\xcf\x11\xe0', b'PK\x03\x04'],
    '.xls': [b'\xd0\xcf\x11\xe0', b'PK\x03\x04'],
    '.ppt': [b'\xd0\xcf\x11\xe0', b'PK\x03\x04'],
    '.7z': [b'7z\xbc\xaf'],
    '.rar': [b'Rar!'],
    '.webm': [b'\x1aE\xdf\xa3'],
    '.gz': [b'\x1f\x8b'],
}
TEXT_EXT = {'.csv', '.json'}       # 纯文本类：不校验魔数，但必须是可解码文本、不含 NUL


def ext_of(filename: str) -> str:
    return os.path.splitext((filename or '').strip())[1].lower()


def check_file(filename: str, content: bytes) -> None:
    """白名单 + 魔数；不符抛 400 明确错误（在转发随州之前拦住，不写库不上传）。"""
    ext = ext_of(filename)
    if not ext:
        raise ChatFileError(400, 'BAD_FILE_EXT', '文件名没有扩展名，无法判断类型')
    if ext not in ALLOWED_EXT:
        raise ChatFileError(400, 'BAD_FILE_EXT',
                            '不支持的文件类型 %s（可用：图片、pdf、office、csv、压缩包）' % ext)
    if not content:
        raise ChatFileError(400, 'EMPTY_FILE', '文件是空的')
    head = content[:64]
    sigs = MAGIC.get(ext)
    if sigs is None:
        if ext in TEXT_EXT:
            if b'\x00' in content:
                raise ChatFileError(400, 'BAD_FILE_TYPE', '.%s 文件里出现二进制内容' % ext.lstrip('.'))
            for enc in ('utf-8', 'gbk'):
                try:
                    content.decode(enc)
                    return
                except UnicodeDecodeError:
                    continue
            raise ChatFileError(400, 'BAD_FILE_TYPE',
                                '.%s 不是可识别的文本（编码不对）' % ext.lstrip('.'))
        return
    if any(head.startswith(s) for s in sigs):
        return
    raise ChatFileError(400, 'BAD_FILE_TYPE',
                        '文件内容与扩展名不符（.%s 需要 %s 文件头），已拒绝上传'
                        % (ext.lstrip('.'), ext.lstrip('.').upper()))


class ChatFileError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _post_upload(url: str, content: bytes, filename: str, mime: str,
                 token: str) -> tuple[int, str]:
    """唯一的 HTTP 出口：测试里 monkeypatch 它，不用起真随州。"""
    headers = {'Authorization': 'Bearer %s' % token} if token else {}
    resp = httpx.post(url, files={'file': (filename, content, mime or 'application/octet-stream')},
                      data={'folder': FOLDER}, headers=headers, timeout=TIMEOUT)
    return resp.status_code, resp.text


def _pick(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, ''):
            return v
    return None


def upload(filename: str, content: bytes, mime: str = '', login: str = '',
           token: str = '') -> dict:
    """上传附件。token 取服务端替该用户存的随州登录态，其次才用调用方传进来的。"""
    from app.chat import suizhou_token

    check_file(filename, content)          # W127：白名单 + 魔数，先拦后传
    base = (settings.suizhou_base_url or '').strip().rstrip('/')
    if not base:
        raise ChatFileError(503, 'UPLOAD_NOT_CONFIGURED',
                            '未配置随州文件服务地址，暂时不能上传附件')
    token = suizhou_token.get(login) or (token or '').strip()
    if not token:
        raise ChatFileError(401, 'SUIZHOU_LOGIN_REQUIRED',
                            '随州登录态已失效，请重新登录后再上传')
    try:
        status, body = _post_upload(base + UPLOAD_PATH, content, filename, mime, token)
    except httpx.TimeoutException as exc:
        raise ChatFileError(504, 'UPLOAD_TIMEOUT', '上传超时，请稍后重试') from exc
    except httpx.HTTPError as exc:
        raise ChatFileError(503, 'UPLOAD_UNAVAILABLE',
                            '连不上文件服务：%s' % type(exc).__name__) from exc

    try:
        data = json.loads(body or '{}')
    except json.JSONDecodeError as exc:
        raise ChatFileError(502, 'UPLOAD_BAD_RESPONSE', '文件服务返回的不是 JSON') from exc
    if not isinstance(data, dict):
        raise ChatFileError(502, 'UPLOAD_BAD_RESPONSE', '文件服务返回格式不认识')

    msg = str(_pick(data, 'msg', 'message') or '')
    code = data.get('code')
    if status in (401, 403) or (code is not None and int(code) not in (0, 200)) \
            or data.get('ok') is False:
        if '登录' in msg or status in (401, 403) or int(code or 0) == 30007:
            suizhou_token.invalidate(login)          # 随州说失效 → 账本立刻作废
            raise ChatFileError(401, 'SUIZHOU_LOGIN_REQUIRED',
                                '随州登录态已失效，请重新登录后再上传')
        raise ChatFileError(502, 'UPLOAD_FAILED', msg or '上传失败（文件服务拒绝）')
    if status >= 500:
        raise ChatFileError(502, 'UPLOAD_BAD_GATEWAY', '文件服务异常（HTTP %d）' % status)

    inner = data.get('data') if isinstance(data.get('data'), dict) else data
    url = _pick(inner, 'fileUrl', 'url')
    if not url:
        raise ChatFileError(502, 'UPLOAD_BAD_RESPONSE', '文件服务没返回访问地址')
    return {
        'url': str(url),
        'file_name': str(_pick(inner, 'fileName', 'name') or filename),
        'file_size': int(_pick(inner, 'fileSize', 'size') or len(content)),
        'mime': str(_pick(inner, 'fileType', 'mime') or mime or ''),
        'file_id': str(_pick(inner, 'fileId', 'id') or ''),
    }
