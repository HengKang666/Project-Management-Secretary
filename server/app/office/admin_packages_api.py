# -*- coding: utf-8 -*-
"""业务系统与标准接入包管理接口（二轮 AP-01）。

前缀 `/api/office/admin`；全部需功能码 `office.admin.config`。
由 admin_data_api 聚合（不改 admin_api.py / api.py 聚合）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.deps import CurrentActor
from app.office import packages
from app.office import policy as office_policy
from app.office.packages import PackageError

# 路由本身不带 prefix：由 admin_data_api.router（/office/admin）聚合挂出，避免双前缀。
router = APIRouter(tags=['办公平台-管理-业务系统/接入包'])


def _admin(actor: CurrentActor = Depends(
        office_policy.require_function('office.admin.config'))) -> CurrentActor:
    return actor


def _raise(exc: PackageError):
    raise HTTPException(status_code=exc.status,
                        detail={'code': exc.code, 'message': exc.message,
                                'errors': list(exc.errors or [])})


class PackageIn(BaseModel):
    content: str
    format: str | None = None
    filename: str = ''
    credentials: dict[str, str] | None = None
    attachments: list[dict] | None = None
    note: str = ''
    auto_scan: bool = True


class CredentialsIn(BaseModel):
    credentials: dict[str, str] = Field(default_factory=dict)


class SystemPatchIn(BaseModel):
    name: str | None = None
    owner_login: str | None = None
    description: str | None = None
    env: str | None = None
    status: str | None = None
    enabled: bool | None = None


@router.post('/access-packages', summary='上传接入包（YAML/JSON，可附 Excel 口径表；保存版本并可自动扫描）')
def access_package_upload(body: PackageIn, actor: CurrentActor = Depends(_admin)):
    try:
        pkg = packages.create_package(
            actor, content=body.content, fmt=body.format, filename=body.filename,
            credentials=body.credentials, attachments=body.attachments, note=body.note)
        if body.auto_scan:
            packages.scan_package(int(pkg['id']), actor)
        out = packages.package_detail(int(pkg['id']))
        out['saved_credentials'] = pkg.get('saved_credentials') or []
        return out
    except PackageError as exc:
        _raise(exc)


@router.get('/access-packages', summary='接入包/版本列表')
def access_package_list(system_id: int | None = None, status: str | None = None,
                        limit: int = 50, offset: int = 0,
                        actor: CurrentActor = Depends(_admin)):
    return packages.package_list(system_id=system_id, status=status,
                                 limit=limit, offset=offset)


@router.get('/access-packages/{package_id}', summary='接入包详情（解析/扫描/导入结果与版本）')
def access_package_detail(package_id: int, actor: CurrentActor = Depends(_admin)):
    try:
        return packages.package_detail(package_id)
    except PackageError as exc:
        _raise(exc)


@router.get('/access-packages/{package_id}/scan', summary='接入包扫描报告')
def access_package_scan_report(package_id: int, actor: CurrentActor = Depends(_admin)):
    try:
        pkg = packages.package_detail(package_id)
    except PackageError as exc:
        _raise(exc)
    return {'package_id': pkg['id'], 'scan_status': pkg['scan_status'],
            'scanned_at': pkg.get('scanned_at'), 'scan_result': pkg.get('scan_result') or {}}


@router.put('/access-packages/{package_id}', summary='编辑接入包（新建版本并重新扫描）')
def access_package_edit(package_id: int, body: PackageIn,
                        actor: CurrentActor = Depends(_admin)):
    try:
        pkg = packages.update_package(
            package_id, actor, content=body.content, fmt=body.format,
            filename=body.filename, credentials=body.credentials,
            attachments=body.attachments, note=body.note)
        if body.auto_scan:
            packages.scan_package(int(pkg['id']), actor)
        out = packages.package_detail(int(pkg['id']))
        out['saved_credentials'] = pkg.get('saved_credentials') or []
        out['previous_package_id'] = int(package_id)
        return out
    except PackageError as exc:
        _raise(exc)


@router.post('/access-packages/{package_id}/scan', summary='重新扫描接入包（连通/结构/草案/报告）')
def access_package_scan(package_id: int, actor: CurrentActor = Depends(_admin)):
    try:
        report = packages.scan_package(package_id, actor)
    except PackageError as exc:
        _raise(exc)
    return {'scan_result': report, 'package': packages.package_detail(package_id)}


@router.post('/access-packages/{package_id}/credentials',
             summary='填写/更新接入包凭证（加密保存，不回显）')
def access_package_credentials(package_id: int, body: CredentialsIn,
                               actor: CurrentActor = Depends(_admin)):
    try:
        return packages.save_credentials(package_id, actor, body.credentials)
    except PackageError as exc:
        _raise(exc)


@router.post('/access-packages/{package_id}/import',
             summary='确认导入接入包（数据源/数据集/字段/对象映射/指标/规则/验收问题/事项挂系统）')
def access_package_import(package_id: int, actor: CurrentActor = Depends(_admin)):
    try:
        result = packages.import_package(package_id, actor)
    except PackageError as exc:
        _raise(exc)
    return {'import': result, 'package': packages.package_detail(package_id)}


@router.get('/biz-systems', summary='业务系统列表（数据集/指标/事项/接口数量）')
def biz_system_list(limit: int = 50, offset: int = 0,
                    actor: CurrentActor = Depends(_admin)):
    return packages.system_list(limit=limit, offset=offset)


@router.get('/biz-systems/{system_id}', summary='业务系统详情（关联项与接入包版本）')
def biz_system_detail(system_id: int, actor: CurrentActor = Depends(_admin)):
    try:
        return packages.system_detail(system_id)
    except PackageError as exc:
        _raise(exc)


@router.patch('/biz-systems/{system_id}', summary='启停/修改业务系统基础信息')
def biz_system_patch(system_id: int, body: SystemPatchIn,
                     actor: CurrentActor = Depends(_admin)):
    try:
        return packages.patch_system(system_id, actor, body.model_dump(exclude_unset=True))
    except PackageError as exc:
        _raise(exc)


@router.get('/biz-systems/{system_id}/cases', summary='该业务系统的接入包事项草案（供事项引擎读取）')
def biz_system_cases(system_id: int, actor: CurrentActor = Depends(_admin)):
    try:
        packages.system_detail(system_id)
        return {'items': packages.imported_cases(system_id)}
    except PackageError as exc:
        _raise(exc)
