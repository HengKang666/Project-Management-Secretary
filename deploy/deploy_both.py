#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按实例表把 merged.tar.gz 发到线上两套（随州 / 宜昌）。

本机发布与 GitHub Actions 用同一份参数，避免「哪套该带 NET/PG」只记在人脑里。

用法：
    python deploy/deploy_both.py --host 47.121.183.81            # 两套
    python deploy/deploy_both.py --host … --only prod            # 只发随州
    python deploy/deploy_both.py --host … --only sandbox         # 只发宜昌
    python deploy/deploy_both.py --dry-run                       # 只打印参数，不连服务器
    python deploy/deploy_both.py … --key-file ~/.ssh/deploy_key  # CI 用密钥登录

口令来源（优先级从高到低）：
    --password > --password-file > 环境变量 DEPLOY_PASSWORD
"""
import argparse
import os
import sys
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parent.parent

# 两套实例的参数。改这里就是改发布口径，别在别处再写一套。
INSTANCES = {
    "prod": {
        "label": "随州 /",
        "app_dir": "/root/agentkownlg",
        "env": {
            "CONTAINER": "kb-merged",
            "PORT": "8200",
            "DB": "ad_new",
            "IMAGE": "kb-merged:latest",
            "PREV_IMAGE": "kb-merged:prev",
            "VOL_PREFIX": "kb_merged",
            "NGINX_CONF": "/etc/nginx/conf.d/kb.conf",
            "SITE_PREFIX": "",
            "HEALTH_PATH": "/health",
            "SITE_CONFIG": "/root/agentkownlg/config/site.json",
            "APP_DIR": "/root/agentkownlg",
            "NET": "kb-prod_kbnet",
            "PG": "kb-postgres",
        },
        "health": "http://{host}/health",
    },
    "sandbox": {
        "label": "宜昌 /sandbox",
        "app_dir": "/root/agentkownlg/sandbox",
        "env": {
            "CONTAINER": "kb-backend-sandbox",
            "PORT": "8210",
            "DB": "skeleton",
            "IMAGE": "kb-sandbox:latest",
            "PREV_IMAGE": "kb-sandbox:prev",
            "VOL_PREFIX": "kb_sandbox",
            "NGINX_CONF": "/etc/nginx/conf.d/sandbox.conf",
            # 宜昌是独立主机名 sandbox.xibuyj.cn（server_name 写死，location / 直接反代 8210），
            # 不是路径前缀。SITE_PREFIX 必须留空，否则会走「追加前缀块」那条分支。
            "SITE_PREFIX": "",
            "HEALTH_PATH": "/health",
            "SITE_CONFIG": "/root/agentkownlg/sandbox/config/site.json",
            "APP_DIR": "/root/agentkownlg/sandbox",
            "NET": "kb-sandbox-net",
            "PG": "kb-pg-sandbox",
        },
        "health": "http://sandbox.xibuyj.cn/health（本机验收：curl -H 'Host: sandbox.xibuyj.cn' http://47.121.183.81/health）",
    },
}


def _remote_cmd(inst) -> str:
    env = " ".join("%s=%s" % (k, v) for k, v in inst["env"].items())
    app = inst["app_dir"]
    return ("cd %s && %s bash deploy.sh %s/merged.tar.gz"
            % (app, env, app))


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default=os.environ.get("DEPLOY_HOST", ""))
    p.add_argument("--user", default=os.environ.get("DEPLOY_USER", "root"))
    p.add_argument("--port", type=int, default=22)
    p.add_argument("--password", default="")
    p.add_argument("--password-file", default="")
    p.add_argument("--key-file", default="")
    p.add_argument("--tar", default=str(ROOT / "dist" / "merged.tar.gz"))
    p.add_argument("--only", choices=["both", "prod", "sandbox"], default="both")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()

    todo = ["prod", "sandbox"] if a.only == "both" else [a.only]

    if a.dry_run:
        for name in todo:
            inst = INSTANCES[name]
            print("== %s（%s）" % (inst["label"], name))
            print("   app_dir: %s" % inst["app_dir"])
            for k, v in inst["env"].items():
                print("   %-13s %s" % (k + ":", v))
        print("\n（--dry-run：没有连服务器）")
        return 0

    tar = Path(a.tar)
    if not tar.is_file():
        print("✗ 找不到部署包：%s（先跑 bash deploy/pack.sh）" % tar)
        return 2
    if not a.host:
        print("✗ 缺 --host 或环境变量 DEPLOY_HOST")
        return 2

    password = a.password
    if not password and a.password_file:
        password = Path(a.password_file).read_text(encoding="utf-8").strip()
    if not password and not a.key_file:
        password = os.environ.get("DEPLOY_PASSWORD", "")
    if not password and not a.key_file:
        print("✗ 没提供口令：用 --password / --password-file / DEPLOY_PASSWORD / --key-file")
        return 2

    failed = []
    for name in todo:
        inst = INSTANCES[name]
        print("\n===== %s =====" % inst["label"], flush=True)
        c = paramiko.SSHClient()
        c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            c.connect(a.host, port=a.port, username=a.user,
                      password=None if a.key_file else password,
                      key_filename=a.key_file or None,
                      timeout=25, banner_timeout=25, auth_timeout=25,
                      look_for_keys=False, allow_agent=False)
            sftp = c.open_sftp()
            sftp.put(str(tar), "%s/merged.tar.gz" % inst["app_dir"])
            sftp.put(str(ROOT / "deploy" / "deploy.sh"), "%s/deploy.sh" % inst["app_dir"])
            sftp.close()
            print("↑ 已上传部署包（%.1f MB）" % (tar.stat().st_size / 1048576), flush=True)

            cmd = _remote_cmd(inst)
            print("▶ %s" % cmd, flush=True)
            chan = c.get_transport().open_session()
            chan.exec_command(cmd)
            for raw in iter(chan.makefile("rb").readline, b""):
                sys.stdout.write(raw.decode("utf-8", "replace"))
                sys.stdout.flush()
            code = chan.recv_exit_status()
            print("远程退出码：%d" % code, flush=True)
            if code != 0:
                failed.append(name)
        except Exception as exc:                       # noqa: BLE001
            print("✗ %s 失败：%s: %s" % (name, type(exc).__name__, exc))
            failed.append(name)
        finally:
            c.close()

    if failed:
        print("\n✗ 失败的实例：%s（看 /root/agentkownlg/deploy.log，deploy.sh 已按回滚逻辑处理）"
              % ", ".join(failed))
        return 1

    print("\n✓ 两套都发完了。验收：")
    for name in todo:
        print("   %s" % INSTANCES[name]["health"].format(host=a.host))
    return 0


if __name__ == "__main__":
    sys.exit(main())
