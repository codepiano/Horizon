"""Register the existing service with a local common-mcp checkout, without printing secrets."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
READ_ONLY = [
    "hz_validate_config", "hz_list_runs", "hz_get_run_meta",
    "hz_get_run_stage", "hz_get_run_summary", "hz_get_metrics",
]
WRITES = [
    "hz_fetch_items", "hz_score_items", "hz_filter_items",
    "hz_enrich_items", "hz_generate_summary", "hz_run_pipeline",
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gateway", type=Path, help="Trusted common-mcp project root")
    parser.add_argument("--config", type=Path, help="Override the gateway's config/gateway.json")
    parser.add_argument("--replace", action="store_true", help="Replace an existing Horizon entry")
    args = parser.parse_args()
    gateway = args.gateway.resolve(strict=True)
    config = args.config.resolve() if args.config else gateway / "config/gateway.json"
    port, = json.loads((ROOT / "control-panel.json").read_text())["ports"]
    token_file = ROOT / ".runtime/mcp.token"
    if token_file.is_symlink() or token_file.stat().st_mode & 0o077:
        parser.error("Invalid gateway credential permissions")
    token = token_file.read_text().strip()
    if len(token) < 32 or not token.isascii() or any(c.isspace() for c in token):
        parser.error("Invalid gateway credential")
    service = {
        "type": "mcp-http", "name": "horizon",
        "description": (
            "Horizon 个人新闻简报。先用 hz_validate_config 查看来源和模型状态。"
            "hz_fetch_items 采集公开或已配置来源并保存本地记录，hz_run_pipeline 使用已授权模型生成简报。"
            "评分、主题去重及扩展阅读可能消耗模型额度。不会自动发送消息。"
        ),
        "url": f"http://127.0.0.1:{port}/mcp",
        "headers": {"Authorization": f"Bearer {token}"},
        "tools": READ_ONLY + WRITES, "readOnlyTools": READ_ONLY,
        "timeoutMs": 300000, "maxResponseBytes": 5000000,
    }
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=ROOT / ".runtime") as directory:
        entry = Path(directory) / "entry.json"
        entry.write_text(json.dumps(service, ensure_ascii=False))
        command = ["node", "scripts/registry.js", "register", "--file", str(entry), "--config", str(config)]
        if args.replace:
            command.append("--replace")
        subprocess.run(command, cwd=gateway, stdout=subprocess.DEVNULL, check=True)
    print(f"Registered horizon on 127.0.0.1:{port} with {len(service['tools'])} tools.")


if __name__ == "__main__":
    main()
