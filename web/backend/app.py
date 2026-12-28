"""Minimal, ultra-fast FastAPI backend for BAQOOL Easy UI Chat + Realtime Heating/Cooling + Alert Recommendations."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .engine import (
    ALLOWED_UPLOAD_EXTS,
    IMAGE_EXTS,
    build_agent_activities,
    commit_pdf_and_excel,
    ingest_files_to_work,
    lookup_sash,
    make_one_line_summary,
    solve_realtime,
    stage_benchmark_case,
)

WEB_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = WEB_ROOT / "data"
SESSIONS_DIR = DATA_DIR / "sessions"
DB_PATH = DATA_DIR / "sessions.db"

app = FastAPI(title="BAQOOL Minimal Web API", version="3.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

SETTINGS_PATH = DATA_DIR / "settings.json"
DEFAULT_SETTINGS: dict[str, Any] = {
    "lang": "ja",
    "default_city": "札幌",
    "default_mode": "heating",
    "llm_provider": "auto",
}

DEFAULT_PLUGINS = [
    {
        "id": "baqool-solver",
        "name": "BAQOOL 連成熱・気流ソルバー",
        "desc": "リアルタイム暖房・冷房連成計算エンジン",
        "enabled": True,
    },
    {
        "id": "sen-sim-cad",
        "name": "図面インジェスト (.jww / .jwc / .pdf)",
        "desc": "柱芯グリッド・布基礎・15種BAQOOL設備記号の自動抽出",
        "enabled": True,
    },
    {
        "id": "sash-catalog",
        "name": "公的サッシ個別U値カタログ (Rule 2-1-3)",
        "desc": "窓品番からの個別熱貫流率照会・推測禁止ゲート",
        "enabled": True,
    },
    {
        "id": "pdf-excel-export",
        "name": "SIM結果.pdf & 検算.xlsx 自動出力",
        "desc": "確定条件からの納品図・原票一括出力",
        "enabled": True,
    },
]


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=15)
    con.row_factory = sqlite3.Row
    return con


def _init_db() -> None:
    with _conn() as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                house_name TEXT NOT NULL,
                summary_line TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'heating',
                controls_json TEXT NOT NULL DEFAULT '{}',
                baseline_temps_json TEXT NOT NULL DEFAULT '{}',
                sim_json TEXT,
                messages_json TEXT NOT NULL DEFAULT '[]',
                artifacts_json TEXT NOT NULL DEFAULT '[]',
                raw_dir TEXT NOT NULL,
                work_dir TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        con.commit()


def _load_settings() -> dict[str, Any]:
    if SETTINGS_PATH.is_file():
        try:
            return {**DEFAULT_SETTINGS, **json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))}
        except Exception:
            pass
    return dict(DEFAULT_SETTINGS)


def _save_settings(cfg: dict[str, Any]) -> dict[str, Any]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    merged = {**_load_settings(), **cfg}
    SETTINGS_PATH.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def _row_to_session(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    return {
        "id": d["id"],
        "house_name": d["house_name"],
        "summary_line": d["summary_line"],
        "mode": d["mode"],
        "controls": json.loads(d["controls_json"] or "{}"),
        "baseline_temps": json.loads(d["baseline_temps_json"] or "{}"),
        "sim": json.loads(d["sim_json"]) if d["sim_json"] else None,
        "messages": json.loads(d["messages_json"] or "[]"),
        "artifacts": json.loads(d["artifacts_json"] or "[]"),
        "raw_dir": d["raw_dir"],
        "work_dir": d["work_dir"],
        "created_at": d["created_at"],
        "updated_at": d["updated_at"],
    }


def _get_session(sid: str) -> dict[str, Any] | None:
    with _conn() as con:
        r = con.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
    return _row_to_session(r) if r else None


def _insert_session(
    *,
    house_name: str,
    summary_line: str = "",
    mode: str = "heating",
    controls: dict[str, Any] | None = None,
    baseline_temps: dict[str, float] | None = None,
    sim: dict[str, Any] | None = None,
    messages: list[dict[str, Any]] | None = None,
    sid: str | None = None,
) -> dict[str, Any]:
    sid = sid or uuid.uuid4().hex[:12]
    base = SESSIONS_DIR / sid
    raw_dir = base / "raw"
    work_dir = base / "work"
    raw_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    now = _now()
    with _conn() as con:
        con.execute(
            """
            INSERT INTO sessions (
                id, house_name, summary_line, mode, controls_json, baseline_temps_json,
                sim_json, messages_json, artifacts_json, raw_dir, work_dir, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sid,
                house_name,
                summary_line,
                mode,
                json.dumps(controls or {}, ensure_ascii=False),
                json.dumps(baseline_temps or {}, ensure_ascii=False),
                json.dumps(sim, ensure_ascii=False) if sim else None,
                json.dumps(messages or [], ensure_ascii=False),
                "[]",
                str(raw_dir),
                str(work_dir),
                now,
                now,
            ),
        )
        con.commit()
    return _get_session(sid)  # type: ignore[return-value]


def _update_session(sid: str, **fields: Any) -> dict[str, Any]:
    json_keys = {
        "controls": "controls_json",
        "baseline_temps": "baseline_temps_json",
        "sim": "sim_json",
        "messages": "messages_json",
        "artifacts": "artifacts_json",
    }
    cols: list[str] = []
    vals: list[Any] = []
    for k, v in fields.items():
        if k in json_keys:
            cols.append(f"{json_keys[k]} = ?")
            vals.append(None if v is None else json.dumps(v, ensure_ascii=False))
        else:
            cols.append(f"{k} = ?")
            vals.append(v)
    cols.append("updated_at = ?")
    vals.append(_now())
    vals.append(sid)
    with _conn() as con:
        con.execute(f"UPDATE sessions SET {', '.join(cols)} WHERE id = ?", vals)
        con.commit()
    return _get_session(sid)  # type: ignore[return-value]


def _seed_if_empty() -> None:
    _init_db()
    with _conn() as con:
        cnt = con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
    if cnt > 0:
        return
    for case_name, display_name in (
        ("sai", "齊様邸"),
        ("shinkawa", "新河様邸"),
        ("koseki", "小関様邸"),
    ):
        sid = uuid.uuid4().hex[:12]
        work_dir = SESSIONS_DIR / sid / "work"
        try:
            stage_benchmark_case(case_name, work_dir)
            sim = solve_realtime(work_dir, mode="heating")
        except Exception:
            continue
        base_temps = {str(r["no"]): r["temp"] for r in sim["rooms"]}
        summary = make_one_line_summary(sim, lang="ja")
        welcome_msg = {
            "id": uuid.uuid4().hex[:10],
            "role": "assistant",
            "content": (
                f"**{display_name}** の連成温熱・換気シミュレーションを準備しました。\n"
                "右側の**温度調節・推奨パネル**で暖房・冷房や外気温・熱源温度をリアルタイム調整すると、"
                "人通口・床ガラリの推奨事項と各室温度がこの画面へ即時反映されます。"
            ),
            "ts": time.strftime("%H:%M"),
        }
        _insert_session(
            sid=sid,
            house_name=display_name,
            summary_line=summary,
            mode="heating",
            controls=sim["controls"],
            baseline_temps=base_temps,
            sim=sim,
            messages=[welcome_msg],
        )


@app.on_event("startup")
def on_startup() -> None:
    _seed_if_empty()


class NewSessionBody(BaseModel):
    house_name: str | None = None
    case_name: str | None = None


class SimulateBody(BaseModel):
    mode: str = "heating"
    outdoor_temp: float | None = None
    source_temp: float | None = None
    grille_filter: bool = False
    extra_grilles: dict[str, int] = Field(default_factory=dict)
    extra_jintsuko: list[int] = Field(default_factory=list)
    reset: bool = False


class SettingsBody(BaseModel):
    lang: str | None = None
    default_city: str | None = None
    default_mode: str | None = None
    llm_provider: str | None = None


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    return {"ok": True, "version": "3.1.0"}


@app.get("/api/plugins")
def api_plugins() -> dict[str, Any]:
    return {"plugins": DEFAULT_PLUGINS}


@app.get("/api/settings")
def api_get_settings() -> dict[str, Any]:
    return _load_settings()


@app.post("/api/settings")
def api_save_settings(body: SettingsBody) -> dict[str, Any]:
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    return _save_settings(patch)


@app.get("/api/sessions")
def api_list_sessions() -> dict[str, Any]:
    with _conn() as con:
        rows = con.execute(
            "SELECT id, house_name, summary_line, mode, updated_at FROM sessions ORDER BY updated_at DESC"
        ).fetchall()
    return {"sessions": [dict(r) for r in rows]}


@app.post("/api/sessions")
def api_create_session(body: NewSessionBody) -> dict[str, Any]:
    if body.case_name:
        sid = uuid.uuid4().hex[:12]
        work_dir = SESSIONS_DIR / sid / "work"
        stage_benchmark_case(body.case_name, work_dir)
        sim = solve_realtime(work_dir, mode="heating")
        base_temps = {str(r["no"]): r["temp"] for r in sim["rooms"]}
        sess = _insert_session(
            sid=sid,
            house_name=body.house_name or sim["project_name"],
            summary_line=make_one_line_summary(sim),
            mode="heating",
            controls=sim["controls"],
            baseline_temps=base_temps,
            sim=sim,
            messages=[{
                "id": uuid.uuid4().hex[:10],
                "role": "assistant",
                "content": f"**{body.house_name or sim['project_name']}** セッションを開始しました。",
                "ts": time.strftime("%H:%M"),
            }],
        )
        return {"session": sess}

    name = body.house_name or "新規物件セッション"
    sess = _insert_session(
        house_name=name,
        summary_line="図面ファイル添付待ち",
        mode="heating",
        messages=[{
            "id": uuid.uuid4().hex[:10],
            "role": "assistant",
            "content": (
                "新しいシミュレーションセッションを作成しました。\n"
                "下の入力欄から **`.jww`・`.jwc`・`.pdf`・`.png`・`.jpeg`・`.jpg`** 図面を添付するか、設計条件を入力してください。"
            ),
            "ts": time.strftime("%H:%M"),
        }],
    )
    return {"session": sess}


@app.get("/api/sessions/{sid}")
def api_get_session(sid: str) -> dict[str, Any]:
    sess = _get_session(sid)
    if not sess:
        raise HTTPException(status_code=404, detail="セッションが見つかりません")
    return {"session": sess}


@app.delete("/api/sessions/{sid}")
def api_delete_session(sid: str) -> dict[str, Any]:
    with _conn() as con:
        cur = con.execute("DELETE FROM sessions WHERE id = ?", (sid,))
        con.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="セッションが見つかりません")
    return {"deleted": True}


@app.post("/api/sessions/{sid}/simulate")
def api_simulate_realtime(sid: str, body: SimulateBody) -> dict[str, Any]:
    """Ultra-fast real-time Heating/Cooling solver + BAQOOL Alert recommendations & Agent activities."""
    sess = _get_session(sid)
    if not sess:
        raise HTTPException(status_code=404, detail="セッションが見つかりません")
    work_dir = Path(sess["work_dir"])
    if not (work_dir / "house_spec.json").is_file():
        raise HTTPException(status_code=400, detail="図面データがまだ読み込まれていません。")

    mode_changed = body.mode != sess["mode"]
    if body.reset:
        out_t = None
        src_t = None
        flt = False
        eg: dict[str, int] = {}
        ej: list[int] = []
    else:
        out_t = None if mode_changed and body.outdoor_temp is None else body.outdoor_temp
        src_t = None if mode_changed and body.source_temp is None else body.source_temp
        flt = body.grille_filter
        eg = {} if mode_changed else body.extra_grilles
        ej = [] if mode_changed else body.extra_jintsuko

    base_temps = sess.get("baseline_temps") or {}
    if mode_changed or body.reset or not base_temps:
        base_sim = solve_realtime(work_dir, mode=body.mode)
        base_temps = {str(r["no"]): r["temp"] for r in base_sim["rooms"]}

    sim = solve_realtime(
        work_dir,
        mode=body.mode,
        outdoor_temp=out_t,
        source_temp=src_t,
        grille_filter=flt,
        extra_grilles=eg,
        extra_jintsuko=ej,
        baseline_temps=base_temps,
    )
    summary_line = make_one_line_summary(sim)
    updated = _update_session(
        sid,
        mode=sim["mode"],
        controls=sim["controls"],
        baseline_temps=base_temps,
        sim=sim,
        summary_line=summary_line,
    )
    return {"session": updated, "sim": sim}


@app.post("/api/sessions/{sid}/chat")
async def api_chat(
    sid: str,
    message: str = Form(default=""),
    files: list[UploadFile] = File(default=[]),
) -> dict[str, Any]:
    sess = _get_session(sid)
    if not sess:
        raise HTTPException(status_code=404, detail="セッションが見つかりません")

    raw_dir = Path(sess["raw_dir"])
    work_dir = Path(sess["work_dir"])
    text = message.strip()
    attachments: list[dict[str, Any]] = []

    for uf in files:
        safe_name = Path(uf.filename or f"upload_{uuid.uuid4().hex[:6]}").name
        ext = Path(safe_name).suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTS:
            raise HTTPException(status_code=400, detail=f"非対応のファイル形式です: {ext}")
        data = await uf.read()
        dst = raw_dir / safe_name
        if dst.exists():
            dst = raw_dir / f"{dst.stem}_{uuid.uuid4().hex[:4]}{dst.suffix}"
            safe_name = dst.name
        dst.write_bytes(data)
        try:
            os.chmod(dst, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        except OSError:
            pass
        attachments.append({
            "filename": safe_name,
            "ext": ext.lstrip("."),
            "isImage": ext in IMAGE_EXTS,
            "sizeBytes": len(data),
            "url": f"/api/sessions/{sid}/files/raw/{safe_name}",
        })

    messages = list(sess.get("messages") or [])
    messages.append({
        "id": uuid.uuid4().hex[:10],
        "role": "user",
        "content": text or f"ファイル {len(attachments)}件を添付しました",
        "attachments": attachments,
        "ts": time.strftime("%H:%M"),
    })

    house_name = sess["house_name"]
    sim = sess.get("sim")
    mode = sess.get("mode", "heating")
    controls = dict(sess.get("controls") or {})
    base_temps = dict(sess.get("baseline_temps") or {})
    artifacts = list(sess.get("artifacts") or [])
    reply_lines: list[str] = []

    if attachments:
        first_stem = Path(attachments[0]["filename"]).stem
        if house_name == "新規物件セッション":
            house_name = first_stem
        ing = ingest_files_to_work(raw_dir, work_dir, city=_load_settings().get("default_city", "札幌"))
        if ing["kind"] in ("cad_pdf", "sen_sim", "spec_json") and (work_dir / "house_spec.json").is_file():
            sim = solve_realtime(work_dir, mode=mode)
            sim["activities"] = build_agent_activities(
                stage="solve",
                house_name=sim.get("project_name") or house_name,
                sim=sim,
                engine_label=str(ing.get("engine")),
                uploaded_names=[a["filename"] for a in attachments],
                missing_windows_cnt=len(ing.get("missing_windows") or []),
            )
            base_temps = {str(r["no"]): r["temp"] for r in sim["rooms"]}
            controls = sim["controls"]
            house_name = sim.get("project_name") or house_name
            reply_lines.append(
                f"📐 **{house_name}** の図面解析が完了しました（`{len(sim['rooms'])}`区画）。\n"
                "右側パネルにて暖房・冷房の切替および人通口・床ガラリの推奨事項を確認できます。"
            )
            if ing.get("missing_windows"):
                mw = ing["missing_windows"]
                reply_lines.append(
                    f"\n⚠️ 個別窓U値が未確認の窓が **{len(mw)}箇所** あります（Rule 2-1-3 推測禁止）。仕様書の個別U値をお知らせください。"
                )
        elif ing["kind"] == "image":
            reply_lines.append(
                f"🖼️ 図面画像（{', '.join(ing['images'])}）を原本保護領域（`raw/`）へ保存しました。\n"
                "自動ブロック抽出・連成計算を行う場合は `.jww`・`.jwc`・ベクター `.pdf` をあわせて添付してください。"
            )
        elif ing["kind"] == "error":
            reply_lines.append(f"⚠️ 図面解析エラー: `{ing.get('error')}`")

    if text:
        m_sash = re.search(r"\b(Q[A-Z]{2,3}[-_]?\d{4,6}[A-Z0-9-]*|SX[A-Z0-9-]+\d{4,6}|EW-[A-Z]+-\d{4,6})\b", text, re.I)
        if m_sash:
            info = lookup_sash(m_sash.group(1))
            if info.get("u_value") is not None:
                reply_lines.append(
                    f"🔍 サッシ `{m_sash.group(1)}` 公的個別U値: **`{info['u_value']} W/m²K`**（{info.get('description') or '-'}）"
                )
            else:
                reply_lines.append(
                    f"⚠️ サッシ `{m_sash.group(1)}` は公的辞書に未登録です。メーカー仕様書の個別U値をご確認ください。"
                )
        elif any(k in text for k in ("PDF", "pdf", "出力", "納品")) and (work_dir / "house_spec.json").is_file():
            arts = commit_pdf_and_excel(
                work_dir,
                outdoor_temp=float(controls.get("outdoor_temp", -10.0)),
                source_temp=float(controls.get("source_temp", 32.0)),
                grille_filter=bool(controls.get("grille_filter", False)),
            )
            artifacts = arts
            if sim:
                sim["activities"] = build_agent_activities(stage="commit", house_name=house_name, sim=sim, artifacts=arts)
            reply_lines.append(f"✅ **最終納品ファイルを生成しました**: {', '.join(a['filename'] for a in arts)}")
        elif (work_dir / "house_spec.json").is_file():
            changed = False
            if any(k in text for k in ("冷房", "夏", "cooling")):
                mode = "cooling"
                controls = {"outdoor_temp": 32.0, "source_temp": 25.0, "grille_filter": False, "extra_grilles": {}, "extra_jintsuko": []}
                changed = True
            elif any(k in text for k in ("暖房", "冬", "heating")):
                mode = "heating"
                controls = {"outdoor_temp": -10.0, "source_temp": 32.0, "grille_filter": False, "extra_grilles": {}, "extra_jintsuko": []}
                changed = True

            m_t = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:℃|°C|度)", text)
            if m_t:
                val = float(m_t.group(1))
                if "外気" in text:
                    controls["outdoor_temp"] = val
                else:
                    controls["source_temp"] = val
                changed = True

            if changed or not reply_lines:
                if changed:
                    base_sim = solve_realtime(work_dir, mode=mode)
                    base_temps = {str(r["no"]): r["temp"] for r in base_sim["rooms"]}
                sim = solve_realtime(
                    work_dir,
                    mode=mode,
                    outdoor_temp=controls.get("outdoor_temp"),
                    source_temp=controls.get("source_temp"),
                    grille_filter=bool(controls.get("grille_filter", False)),
                    extra_grilles=controls.get("extra_grilles") or {},
                    extra_jintsuko=controls.get("extra_jintsuko") or [],
                    baseline_temps=base_temps,
                )
                controls = sim["controls"]
                s = sim["summary"]
                m_lbl = "冷房" if mode == "cooling" else "暖房"
                reply_lines.append(
                    f"**{house_name}・{m_lbl}計算を更新しました**\n"
                    f"- 最低 **{(s['min_hab'] or {}).get('name')} {(s['min_hab'] or {}).get('temp')}℃** ～ 最高 **{(s['max_hab'] or {}).get('name')} {(s['max_hab'] or {}).get('temp')}℃**（温度差 `{s['spread_c']}℃`）\n"
                    f"- 総負荷 `{s['load_kw']} kW` ・ 実質換気 `{s['ach_h']} 回/h` ・ 判定: {'✅ 基準OK' if s['passes'] else '⚠️ 要確認'}"
                )

    if not reply_lines:
        reply_lines.append("図面ファイル（`.jww`・`.jwc`・`.pdf`・`.png`・`.jpg`）を添付するか、条件を入力してください。")

    messages.append({
        "id": uuid.uuid4().hex[:10],
        "role": "assistant",
        "content": "\n".join(reply_lines),
        "artifacts": artifacts if any(k in text for k in ("PDF", "pdf", "出力", "納品")) else [],
        "ts": time.strftime("%H:%M"),
    })

    summary_line = make_one_line_summary(sim) if sim else sess["summary_line"]
    updated = _update_session(
        sid,
        house_name=house_name,
        summary_line=summary_line,
        mode=mode,
        controls=controls,
        baseline_temps=base_temps,
        sim=sim,
        messages=messages,
        artifacts=artifacts,
    )
    return {"session": updated}


@app.post("/api/sessions/{sid}/commit")
def api_commit(sid: str) -> dict[str, Any]:
    sess = _get_session(sid)
    if not sess:
        raise HTTPException(status_code=404, detail="セッションが見つかりません")
    work_dir = Path(sess["work_dir"])
    if not (work_dir / "house_spec.json").is_file():
        raise HTTPException(status_code=400, detail="house_spec.json が見つかりません")
    controls = sess.get("controls") or {}
    arts = commit_pdf_and_excel(
        work_dir,
        outdoor_temp=float(controls.get("outdoor_temp", -10.0)),
        source_temp=float(controls.get("source_temp", 32.0)),
        grille_filter=bool(controls.get("grille_filter", False)),
    )
    sim = sess.get("sim")
    if sim:
        sim["activities"] = build_agent_activities(
            stage="commit",
            house_name=sess["house_name"],
            sim=sim,
            artifacts=arts,
        )
    messages = list(sess.get("messages") or [])
    messages.append({
        "id": uuid.uuid4().hex[:10],
        "role": "assistant",
        "content": f"✅ **{sess['house_name']}** の最終納品ファイルを生成しました（`SIM結果.pdf`・`検算.xlsx`）",
        "artifacts": arts,
        "ts": time.strftime("%H:%M"),
    })
    updated = _update_session(sid, sim=sim, artifacts=arts, messages=messages)
    return {"session": updated, "artifacts": arts}


@app.get("/api/sessions/{sid}/files/{scope}/{filename}")
def api_serve_file(sid: str, scope: str, filename: str) -> FileResponse:
    sess = _get_session(sid)
    if not sess or scope not in ("raw", "work"):
        raise HTTPException(status_code=404, detail="ファイルが見つかりません")
    safe = Path(filename).name
    fp = Path(sess[f"{scope}_dir"]) / safe
    if not fp.is_file():
        raise HTTPException(status_code=404, detail="ファイルが見つかりません")
    return FileResponse(path=str(fp), filename=safe)
