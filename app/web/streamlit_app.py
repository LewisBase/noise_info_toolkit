# -*- coding: utf-8 -*-
"""Streamlit visualization for the noise toolkit.

The field UI intentionally keeps the older four-tab workflow (live, history,
sessions, system status), now backed by the versioned API and the 10 s/1 s
streaming database.  Directory selection is server-side; no Tk dialog is used.
"""
from __future__ import annotations

import io
import json
import os
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components
from scipy import signal
from scipy.io import wavfile

from app.domain.energy import summarize
from app.web.api_client import ApiClient, ApiError
from app.web.formatters import BAND_ORDER, band_series, fmt

TZ = ZoneInfo(os.getenv("NIT_TIMEZONE", "Asia/Shanghai"))


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _set_monitor_dir(path: str) -> None:
    st.session_state["monitor_dir_input"] = path


def _local_time(value: str | None) -> str:
    if not value:
        return "尚无"
    try:
        return datetime.fromisoformat(value).astimezone(TZ).strftime(
            "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return str(value)


def _cumulative_dose_frame(frame: pd.DataFrame,
                           fields: list[str]) -> pd.DataFrame | None:
    if "calibrated" in frame and not frame["calibrated"].all():
        return None
    data: dict[str, object] = {}
    for field in fields:
        cumulative = "cumulative_" + field
        if cumulative in frame.columns and frame[cumulative].notna().any():
            data[field] = frame[cumulative]
        elif field in frame.columns and frame[field].notna().any():
            data[field] = frame[field].fillna(0.0).cumsum()
    if not data:
        return None
    result = pd.DataFrame({"timestamp": frame["timestamp"]})
    for field, values in data.items():
        result[field] = values
    return result


def _frame(rows: list[dict]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame()
    frame = pd.DataFrame(rows)
    if "timestamp_utc" in frame:
        frame["timestamp"] = pd.to_datetime(
            frame["timestamp_utc"], format="mixed", utc=True, errors="coerce").dt.tz_convert(TZ)
    return frame


def _run_started(client: ApiClient) -> str | None:
    try:
        return client.monitor_config().get("processing", {}).get("started_at")
    except Exception:
        return None


def _history(client: ApiClient, channel: str, hours: float = 1.0,
             limit: int = 1000, since: str | None = None) -> pd.DataFrame:
    now = datetime.now(TZ)
    return _frame(client.history(channel, now - timedelta(hours=hours), now,
                                 limit=limit, recorded_since=since))


def _events_for_chart(client: ApiClient, channel: str,
                      limit: int = 50) -> list[dict]:
    try:
        session = client.current_session(channel)
        if session is None:
            sessions = client.sessions(started_since=_run_started(client))
            if not sessions:
                return []
            session = sessions[0]
        return client.events(session["id"], channel, limit=limit)
    except Exception:
        return []


def _add_event_markers(fig, events: list[dict]) -> None:
    colors = {80: "red", 50: "orange", 20: "gold"}
    for event in events[:30]:
        try:
            stamp = pd.to_datetime(event["start_time_utc"], utc=True).tz_convert(TZ)
        except Exception:
            continue
        fig.add_vline(
            x=stamp, line_dash="dot",
            line_color=colors.get(event.get("severity"), "gray"),
            annotation_text=f"E{event.get('severity', '')}",
            annotation_position="top")


def _wav_arrays(data: bytes) -> tuple[int, np.ndarray]:
    sample_rate, samples = wavfile.read(io.BytesIO(data))
    samples = np.asarray(samples)
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if np.issubdtype(samples.dtype, np.integer):
        peak = float(np.iinfo(samples.dtype).max)
        samples = samples.astype(np.float64) / peak
    else:
        samples = samples.astype(np.float64)
    return int(sample_rate), samples


def _render_event_audio(data: bytes) -> None:
    try:
        sample_rate, samples = _wav_arrays(data)
    except Exception as exc:
        st.caption(f"无法解析事件波形：{exc}")
        return
    if samples.size == 0:
        st.caption("事件音频为空")
        return
    step = max(1, samples.size // 20000)
    times = np.arange(0, samples.size, step) / sample_rate
    fig = px.line(x=times, y=samples[::step],
                  labels={"x": "时间 (s)", "y": "幅值"},
                  title="事件波形")
    st.plotly_chart(fig, width="stretch")

    nperseg = min(1024, max(64, samples.size // 8 or 64))
    try:
        frequencies, times_spec, power = signal.spectrogram(
            samples, fs=sample_rate, nperseg=nperseg)
        fig = go.Figure(go.Heatmap(
            x=times_spec, y=frequencies,
            z=10 * np.log10(power + 1e-30),
            colorscale="Viridis",
            colorbar={"title": "dB"},
        ))
        fig.update_layout(title="事件频谱", xaxis_title="时间 (s)",
                          yaxis_title="频率 (Hz)")
        st.plotly_chart(fig, width="stretch")
    except Exception as exc:
        st.caption(f"无法生成事件频谱：{exc}")


def _spectrum_frame(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty or "freq_spl" not in frame:
        return pd.DataFrame()
    records = []
    for _, row in frame.iterrows():
        values = row.get("freq_spl") or {}
        if not isinstance(values, dict):
            continue
        record = {"timestamp": row["timestamp"]}
        record.update({name: values.get(name) for name in BAND_ORDER})
        records.append(record)
    if not records:
        return pd.DataFrame()
    frame = pd.DataFrame(records).set_index("timestamp")
    if frame.index.has_duplicates:
        frame = frame.groupby(level=0).mean()
    return frame


# ---------------------------------------------------------------------------
# sidebar
# ---------------------------------------------------------------------------
def render_sidebar(client: ApiClient, channels: list[str]
                   ) -> tuple[str, list[str], bool, int]:
    st.sidebar.header("配置选项")

    try:
        monitor = client.monitor_config()
    except Exception as exc:
        st.sidebar.warning(f"监控配置不可用：{exc}")
        monitor = {}
    try:
        export_job = client.export_status().get("job") or {}
    except Exception:
        export_job = {}
    current_dir = monitor.get("watch_directory", "")
    st.session_state.setdefault("monitor_dir_input", current_dir)

    directory = st.sidebar.text_input(
        "音频文件目录（服务器路径）",
        key="monitor_dir_input",
        help="输入 TDMS 所在目录；可先用下方“浏览目录”选择子目录。",
    )

    if st.sidebar.button("📁 浏览目录", width="stretch"):
        try:
            st.session_state["dir_listing"] = client.list_dirs(directory or None)
        except Exception as exc:
            st.sidebar.error(f"目录浏览失败：{exc}")
            st.session_state.pop("dir_listing", None)

    listing = st.session_state.get("dir_listing")
    if listing:
        st.sidebar.caption(f"当前目录：{listing.get('path')}")
        options = [item["path"] for item in listing.get("dirs", [])]
        if options:
            selected = st.sidebar.selectbox("子目录", options, key="dir_selected")
            st.sidebar.button(
                "使用选中的子目录", width="stretch",
                on_click=_set_monitor_dir, args=(selected,))
        else:
            st.sidebar.caption("该目录下没有子目录")

    start_col, stop_col = st.sidebar.columns(2)
    with start_col:
        start = st.button("▶ 开始监测", type="primary", width="stretch")
    with stop_col:
        stop = st.button("■ 停止监测", width="stretch")
    if start:
        try:
            client.start_monitor(directory)
            st.sidebar.success("监测已启动")
            st.session_state.pop("dir_listing", None)
            st.rerun()
        except Exception as exc:
            st.sidebar.error(f"启动失败：{exc}")
    if stop:
        try:
            client.stop_monitor()
            st.rerun()
        except Exception as exc:
            st.sidebar.error(f"停止失败：{exc}")

    processing = monitor.get("processing", {})
    if processing.get("running"):
        st.sidebar.success("🟢 监测运行中")
        st.sidebar.caption(
            f"目录：{processing.get('watch_dir', current_dir)}\n"
            f"实时监听：{'是' if processing.get('watching') else '否（仅扫描）'}\n"
            f"队列：{processing.get('queue_depth', 0)}\n"
            f"最近处理：{_local_time(processing.get('last_processed_at'))}")
    else:
        st.sidebar.info("⚪ 监测未启动")
        if processing.get("last_processed_at"):
            st.sidebar.caption(
                f"最近处理：{_local_time(processing.get('last_processed_at'))}\n"
                f"最后文件：{processing.get('last_processed_file') or '—'}")

    export_state = export_job.get("state")
    if export_state == "running":
        st.sidebar.info("📤 结果正在后台导出…")
    elif export_state == "done":
        paths = export_job.get("result") or {}
        if paths:
            st.sidebar.caption("最近导出 · 每个文件最多 20 万行，总数见 manifest 清单")
            for kind, path in paths.items():
                st.sidebar.code(path, language=None)
        else:
            st.sidebar.caption("最近一次导出没有可导出的数据")
    elif export_state == "failed":
        st.sidebar.error(f"导出失败：{export_job.get('error')}")

    if st.sidebar.button("📤 导出全部结果", width="stretch"):
        try:
            client.export_results()
            st.rerun()
        except Exception as exc:
            st.sidebar.error(f"导出失败：{exc}")

    st.sidebar.markdown("---")
    st.sidebar.subheader("测量会话")
    try:
        current = client.current_session(st.session_state.get("channel"))
    except Exception:
        current = None
    if current:
        st.sidebar.success(f"🟢 会话运行中：{current['id'][:8]}…")
        st.sidebar.caption(f"通道：{current.get('channel')} / {current.get('profile')}")
        if st.sidebar.button("🔴 停止当前会话", width="stretch"):
            try:
                client.stop_session(current["id"])
                st.rerun()
            except Exception as exc:
                st.sidebar.error(f"停止会话失败：{exc}")
    else:
        st.sidebar.warning("⚪ 无活动会话")
        if st.sidebar.button("🟢 新建会话", width="stretch"):
            try:
                client.create_session(st.session_state.get("channel", channels[0]))
                st.rerun()
            except Exception as exc:
                st.sidebar.error(f"创建会话失败：{exc}")

    st.sidebar.markdown("---")
    st.sidebar.subheader("通道")
    if st.sidebar.button("🔄 刷新通道", width="stretch"):
        st.rerun()
    preferred_channel = None
    try:
        latest_files = client.file_results(limit=1).get("items", [])
        if latest_files:
            preferred_channel = latest_files[0].get("channel")
    except Exception:
        pass
    default_index = (channels.index(preferred_channel)
                     if preferred_channel in channels else 0)
    channel = st.sidebar.selectbox(
        "麦克风通道（自动识别）", channels, index=default_index,
        key="channel")
    compare_options = [item for item in channels if item != channel]
    compare_channels = st.sidebar.multiselect(
        "对比通道", compare_options, default=[],
        help="实时页显示各通道最新窗口，历史页按时间配对比较 LAeq。")
    st.sidebar.caption("实时页由 SSE 驱动；历史页使用服务端查询。")
    return channel, compare_channels


# ---------------------------------------------------------------------------
# live tab
# ---------------------------------------------------------------------------
def _render_sse_ticker(client: ApiClient, channel: str,
                       since: str | None = None) -> None:
    url = client.stream_url(channel=channel, since=since, limit=500)
    components.html(f"""
    <div style="font-family:system-ui;color:#e8eef8;background:#111827;
                border-radius:10px;padding:12px 16px">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <b>SSE 实时流</b>
        <span id="sse-state" style="font-size:12px;color:#fbbf24">连接中…</span>
      </div>
      <div style="display:grid;grid-template-columns:repeat(5,1fr);gap:8px;
                  margin-top:10px">
        <div><small>LAeq</small><div id="m-laeq" style="font-size:20px">—</div></div>
        <div><small>LCeq</small><div id="m-lceq" style="font-size:20px">—</div></div>
        <div><small>LAF</small><div id="m-laf" style="font-size:20px">—</div></div>
        <div><small>LZpeak</small><div id="m-lzpeak" style="font-size:20px">—</div></div>
        <div><small>NIOSH 剂量</small><div id="m-dose" style="font-size:20px">—</div></div>
      </div>
      <div id="sse-event" style="margin-top:8px;color:#f87171;font-size:13px"></div>
      <div id="sse-recent" style="margin-top:6px;font-size:12px;color:#cbd5e1"></div>
      <canvas id="spark" width="900" height="70" style="width:100%;margin-top:8px"></canvas>
    </div>
    <script>
    const es = new EventSource({url!r});
    const state = document.getElementById('sse-state');
    const fmt = (v, unit) => v === null || v === undefined ? '—' : Number(v).toFixed(1) + ' ' + unit;
    let history = [];
    let recent = [];
    const rows = document.getElementById('sse-recent');
    function renderRecent() {{
      rows.innerHTML = `<div style="display:flex;gap:14px;color:#64748b;padding:2px 0">
          <span style="width:145px">时间</span><span style="width:55px">文件</span>
          <span>LAeq</span><span>LAF</span><span>LZpeak</span></div>` +
        recent.map((r) =>
        `<div style="display:flex;gap:14px;border-top:1px solid #1f2937;padding:2px 0">
           <span style="width:145px;color:#94a3b8">${{r.time}}</span>
           <span style="width:55px;color:#94a3b8">#${{r.fid}}</span>
           <span>${{r.laeq}}</span><span>${{r.laf}}</span>
           <span>${{r.lzpeak}}</span></div>`).join('');
    }}
    es.onopen = () => {{ state.textContent = '已连接'; state.style.color = '#34d399'; }};
    es.onerror = () => {{ state.textContent = '重连中'; state.style.color = '#fbbf24'; }};
    es.addEventListener('metric', (ev) => {{
      const m = JSON.parse(ev.data).item;
      document.getElementById('m-laeq').textContent = fmt(m.laeq, 'dBA');
      document.getElementById('m-lceq').textContent = fmt(m.lceq, 'dBC');
      document.getElementById('m-laf').textContent = fmt(m.laf, 'dBA');
      document.getElementById('m-lzpeak').textContent = fmt(m.lzpeak, 'dB');
      document.getElementById('m-dose').textContent = fmt(m.dose_niosh, '%');
      recent.unshift({{
        time: (m.timestamp_utc || '').replace('T', ' ').slice(0, 19),
        fid: m.file_result_id === null || m.file_result_id === undefined ? '-' : m.file_result_id,
        laeq: fmt(m.laeq, 'dBA'), laf: fmt(m.laf, 'dBA'),
        lzpeak: fmt(m.lzpeak, 'dB')
      }});
      if (recent.length > 16) recent.pop();
      renderRecent();
      if (m.laeq !== null && m.laeq !== undefined) {{
        history.push(Number(m.laeq)); if (history.length > 180) history.shift();
      }}
      draw();
    }});
    es.addEventListener('event', (ev) => {{
      const e = JSON.parse(ev.data).item;
      document.getElementById('sse-event').textContent =
        '新事件 ' + (e.event_type || '') + ' / severity=' + (e.severity || '');
    }});
    function draw() {{
      const c = document.getElementById('spark'), ctx = c.getContext('2d');
      ctx.clearRect(0, 0, c.width, c.height);
      if (history.length < 2) return;
      const min = Math.min(...history), max = Math.max(...history);
      const span = Math.max(1, max - min);
      ctx.strokeStyle = '#38bdf8'; ctx.lineWidth = 2; ctx.beginPath();
      history.forEach((v, i) => {{
        const x = i * c.width / (history.length - 1);
        const y = c.height - (v - min) / span * (c.height - 10) - 5;
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }});
      ctx.stroke();
    }}
    </script>
    """, height=320, scrolling=False)


def _render_zero_metrics() -> None:
    st.info("监测未启动；以下指标按零显示。点击侧边栏“开始监测”后显示本次监测结果。")
    c = st.columns(4)
    c[0].metric("LAeq", fmt(0.0))
    c[1].metric("LCeq", fmt(0.0))
    c[2].metric("LZeq", fmt(0.0))
    c[3].metric("LAF", fmt(0.0))
    c = st.columns(4)
    c[0].metric("LAS", fmt(0.0))
    c[1].metric("LZpeak", fmt(0.0))
    c[2].metric("LCpeak", fmt(0.0))
    c[3].metric("LAPeak", fmt(0.0))
    c = st.columns(4)
    for label in ("NIOSH", "OSHA PEL", "OSHA HCA", "EU/ISO"):
        c[("NIOSH", "OSHA PEL", "OSHA HCA", "EU/ISO").index(label)].metric(
            label, fmt(0.0, "%", 3))


def _render_live_body(client: ApiClient, channel: str) -> None:
    try:
        monitor = client.monitor_config().get("processing", {})
    except Exception as exc:
        st.warning(f"监测状态不可用：{exc}")
        return
    if not monitor.get("running"):
        _render_zero_metrics()
        return
    try:
        m = client.latest(channel, since=monitor.get("started_at"))
    except ApiError as exc:
        _render_zero_metrics()
        st.caption(f"本次运行暂时没有数据：{exc}")
        return

    st.caption(
        f"最新入库记录（非麦克风实时值） / "
        f"会话 {str(m.get('session_id', ''))[:8]}… / "
        f"时间 {m.get('timestamp_utc')} / "
        f"{m.get('level_unit', 'dB')} / "
        f"校准：{'是' if m.get('calibrated') else '否'}")
    if m.get("event_type"):
        st.warning(f"当前窗口异常：type={m.get('event_type')} severity={m.get('event_severity')}")
    flags = []
    if m.get("overload"):
        flags.append("过载")
    if m.get("underrange"):
        flags.append("欠量程")
    if m.get("wearing") is False:
        flags.append("未佩戴")
    if m.get("artifact"):
        flags.append("伪迹")
    if flags:
        st.error("质量标志：" + " / ".join(flags))

    st.markdown("**声级指标（10 s 窗口）**")
    c = st.columns(4)
    c[0].metric("LAeq", fmt(m.get("laeq")))
    c[1].metric("LCeq", fmt(m.get("lceq")))
    c[2].metric("LZeq", fmt(m.get("lzeq")))
    c[3].metric("LAF", fmt(m.get("laf")))
    c = st.columns(4)
    c[0].metric("LAS", fmt(m.get("las")))
    c[1].metric("LZpeak", fmt(m.get("lzpeak")))
    c[2].metric("LCpeak", fmt(m.get("lcpeak")))
    c[3].metric("LAPeak", fmt(m.get("lapeak")))

    st.markdown("**噪声剂量（当前 10 s 窗口）**")
    c = st.columns(4)
    c[0].metric("NIOSH", fmt(m.get("dose_niosh"), "%", 3))
    c[1].metric("OSHA PEL", fmt(m.get("dose_osha_pel"), "%", 3))
    c[2].metric("OSHA HCA", fmt(m.get("dose_osha_hca"), "%", 3))
    c[3].metric("EU/ISO", fmt(m.get("dose_eu_iso"), "%", 3))

    names, values = band_series(m.get("freq_spl"))
    if any(v is not None for v in values):
        fig = px.bar(x=names, y=values, labels={"x": "频段", "y": "SPL (dB)"},
                     title="1/3 倍频程频谱")
        st.plotly_chart(fig, width="stretch")
    else:
        st.info("当前窗口暂无 1/3 倍频程数据")

    frame = _history(client, channel, hours=1.0, limit=500,
                     since=monitor.get("started_at"))
    if frame.empty:
        return

    st.markdown("**最近 1 小时时间历程**")
    fig = px.line(frame, x="timestamp", y=["laeq", "lceq", "laf", "las"],
                  labels={"value": "dB", "variable": "指标"},
                  title="声级与时间计权")
    st.plotly_chart(fig, width="stretch")

    c = st.columns(2)
    with c[0]:
        fig = px.line(frame, x="timestamp", y=["lzpeak", "lcpeak", "lapeak"],
                      labels={"value": "dB", "variable": "峰值"},
                      title="峰值声级")
        st.plotly_chart(fig, width="stretch")
    with c[1]:
        kurt_cols = [col for col in ("kurtosis_total", "kurtosis_a",
                                     "kurtosis_c", "beta_kurtosis")
                     if col in frame and frame[col].notna().any()]
        if kurt_cols:
            fig = px.line(frame, x="timestamp", y=kurt_cols,
                          labels={"value": "峰度", "variable": "类型"},
                          title="峰度")
            if "beta_kurtosis" in kurt_cols:
                fig.add_hline(y=3.0, line_dash="dash", line_color="gray",
                              annotation_text="β=3")
            st.plotly_chart(fig, width="stretch")
        else:
            st.info("暂无峰度数据")

    dose_cols = [col for col in ("dose_niosh", "dose_osha_pel",
                                 "dose_osha_hca", "dose_eu_iso")
                 if col in frame and frame[col].notna().any()]
    if dose_cols:
        cumulative = frame[["timestamp"] + dose_cols].copy()
        for col in dose_cols:
            cumulative[col] = cumulative[col].fillna(0.0).cumsum()
        fig = px.line(cumulative, x="timestamp", y=dose_cols,
                      labels={"value": "累计剂量 (%)", "variable": "标准"},
                      title="窗口剂量累计")
        st.plotly_chart(fig, width="stretch")

    spectrum = _spectrum_frame(frame)
    if not spectrum.empty:
        fig = px.imshow(spectrum.T, aspect="auto", origin="lower",
                        labels={"x": "时间", "y": "频段", "color": "SPL (dB)"},
                        title="频谱时间热力图")
        st.plotly_chart(fig, width="stretch")

    with st.expander("查看最近 20 条 10 s 数据"):
        st.dataframe(frame.tail(20), width="stretch")


def render_realtime(client: ApiClient, channel: str,
                    compare_channels: list[str] | None = None) -> None:
    st.subheader(f"{channel} 实时监控")
    try:
        processing = client.monitor_config().get("processing", {})
    except Exception:
        processing = {}
    running = bool(processing.get("running"))
    # If not running, use a future timestamp so the SSE initial replay is empty.
    since = processing.get("started_at")
    if not running or not since:
        since = datetime.now(timezone.utc).isoformat()
    url = client.stream_url(channel=channel, since=since, limit=500, compare=compare_channels)
    template = Path(__file__).with_name("live_sse.html").read_text(
        encoding="utf-8")
    config = {"url": url, "channel": channel, "compare": compare_channels or [],
              "timezone": str(TZ)}
    html = template.replace("__CONFIG__", json.dumps(config).replace("<", r"\u003c"))
    components.html(html, height=1100, scrolling=True)
    if not running:
        st.caption("监测未启动；SSE 连接后，开始监测并处理新文件即会显示窗口。")


# ---------------------------------------------------------------------------
# history tab
# ---------------------------------------------------------------------------
def _render_summary(payload: dict) -> None:
    stats = payload.get("summary")
    scope = "全部筛选结果" if stats is not None else "本页"
    if stats is None:
        stats = summarize(payload["items"])
    if stats.get("mixed_units"):
        st.warning(f"{scope}包含不同单位或校准状态，已停用跨组汇总。")
        return
    seconds = stats.get("measured_s", 0)
    st.caption(f"{scope} · LAeq 有效 {seconds:g} s / 共 {stats['duration_s']:g} s")
    unit = (payload["items"][0].get("level_unit") if payload["items"] else None) or "dB"
    metrics = [("平均 LAeq", "laeq"), ("最大 LZpeak", "lzpeak"),
               ("最大 LCpeak", "lcpeak"), ("NIOSH 累计", "dose_niosh")]
    if stats.get("laeq_adjusted") is not None:
        metrics += [("平均 LAeq（校正）", "laeq_adjusted"),
                    ("NIOSH 累计（校正）", "dose_niosh_adjusted")]
    for col, (label, key) in zip(st.columns(len(metrics)), metrics):
        value = stats.get(key)
        if key == "laeq" and value is None:
            text = "有效静音" if seconds else "无有效数据"
        elif key.startswith("dose"):
            text = fmt(value, "%", 3)
        else:
            text = fmt(value, unit)
        col.metric(label, text)


def _paired_levels(primary: pd.DataFrame, other: pd.DataFrame) -> pd.DataFrame:
    """Never pair by row position, duplicate times or unequal references."""
    def unique(frame):
        return frame[~frame.timestamp.duplicated(keep=False)].set_index("timestamp")

    left = unique(primary)
    right = unique(other).reindex(left.index)
    matched = left.duration_s.eq(right.duration_s)
    for key in ("level_unit", "calibrated", "coverage"):
        if key in left or key in right:
            if key not in left or key not in right:
                matched &= False
            else:
                matched &= left[key].eq(right[key])
    for frame in (left, right):
        if "valid" in frame:
            matched &= frame.valid.eq(True)
    data = pd.DataFrame(index=left.index)
    data["primary"] = left.laeq
    data["other"] = right.laeq.where(matched)
    data["delta_db"] = data.other - data.primary
    for name, frame in (("primary", left), ("other", right)):
        if "calibration_id" in frame:
            data[name + "_calibration_id"] = frame.calibration_id
        if "level_unit" in frame:
            data[name + "_unit"] = frame.level_unit
    if "freq_spl" in left and "freq_spl" in right:
        for band in BAND_ORDER:
            a = pd.to_numeric(left.freq_spl.str.get(band), errors="coerce")
            b = pd.to_numeric(right.freq_spl.str.get(band), errors="coerce")
            data[f"delta_{band}"] = (b - a).where(matched)
    return data.reset_index()


def _render_channel_compare(client, channel, names, frame, start, end, aggregate, since):
    # Restrict secondary queries to the visible primary range, including
    # the last minute's original windows. Never shift matches across gaps.
    lower = max(start, frame.timestamp.min().to_pydatetime())
    upper = frame.timestamp.max().to_pydatetime()
    if aggregate == "minute":
        upper += timedelta(minutes=1, microseconds=-1)
    for name in names:
        try:
            page = client.history_page(name, lower, min(upper, end), limit=10000,
                                       offset=0, aggregate=aggregate, recorded_since=since)
        except Exception as exc:
            st.warning(f"{name} 加载失败，{exc}")
            continue
        if not page["items"]:
            st.info(f"{name} 在本页时间范围内没有数据")
            continue
        if page["total"] > len(page["items"]):
            st.warning(f"{name} 返回记录不完整，请缩小范围后对比。")
            continue
        pairs = _paired_levels(frame, _frame(page["items"]))
        count = pairs.delta_db.count()
        st.caption(f"{name} − {channel} · 本页配对 {count}/{len(frame)}"
                   f"（{count / len(frame):.1%}）。仅配对时间、时长、单位和校准状态相同的有效记录。")
        if not count:
            continue
        fig = go.Figure()
        for field, label in (("primary", channel), ("other", name), ("delta_db", "ΔLAeq")):
            fig.add_scatter(x=pairs.timestamp, y=pairs[field], name=label,
                            mode="lines+markers", connectgaps=False,
                            yaxis="y2" if field == "delta_db" else "y")
        fig.update_layout(title="本页 LAeq 对比", yaxis_title="LAeq (dB)",
                          yaxis2=dict(title="差值 (dB)", overlaying="y", side="right"))
        st.plotly_chart(fig, width="stretch")
        st.download_button(f"导出本页配对和频带差 · {name}",
                           pairs.to_csv(index=False).encode("utf-8-sig"),
                           file_name="comparison.csv", mime="text/csv")


def render_history(client: ApiClient, channel: str,
                   compare_channels: list[str] | None = None) -> None:
    st.subheader(f"{channel} 历史数据")
    c = st.columns(3)
    start_date = c[0].date_input(
        "开始日期", datetime.now(TZ).date() - timedelta(days=7), key="hist_start")
    end_date = c[1].date_input(
        "结束日期", datetime.now(TZ).date(), key="hist_end")
    limit = c[2].number_input("每页记录数", 50, 10000, 500, step=50)
    c = st.columns(2)
    aggregate = c[0].selectbox("聚合粒度", ["minute", "raw"],
                               format_func=lambda x: "按分钟" if x == "minute" else "10 s 原始")
    page = c[1].number_input("页码", min_value=1, value=1, step=1)
    start = datetime.combine(start_date, time.min, TZ)
    end = datetime.combine(end_date, time.max, TZ)
    if start > end:
        st.error("开始日期不能晚于结束日期")
        return
    since = _run_started(client) if st.checkbox("仅本次监测入库的数据") else None
    try:
        payload = client.history_page(
            channel, start, end, limit=int(limit),
            offset=(int(page) - 1) * int(limit), aggregate=aggregate,
            recorded_since=since)
        frame = _frame(payload.get("items", []))
    except Exception as exc:
        st.error(f"历史数据加载失败：{exc}")
        return
    if frame.empty:
        st.info("该时间范围没有数据（或页码超出范围）")
        return

    total = int(payload.get("total", len(frame)))
    pages = max(1, (total + int(limit) - 1) // int(limit))
    has_adjusted = (
        "laeq_adjusted" in frame.columns
        and frame["laeq_adjusted"].notna().any())
    lambda_text = ""
    if aggregate == "minute" and payload.get("kurtosis_lambda") is not None:
        lambda_text = f"；峰度校正 λ={float(payload['kurtosis_lambda']):g}"
    st.caption(
        f"共 {total} 条；第 {page}/{pages} 页；时间按 {TZ} 显示；"
        f"聚合={'分钟' if aggregate == 'minute' else '10 s'}{lambda_text}")
    _render_summary(payload)
    if compare_channels:
        _render_channel_compare(client, channel, compare_channels, frame, start,
                                end, aggregate, since)
    st.caption("以下图表和明细显示本页记录。分钟累计量从筛选起点开始计算。")
    y_cols = ["laeq", "lceq", "laf", "las"]
    if has_adjusted:
        y_cols.insert(1, "laeq_adjusted")
    fig = px.line(frame, x="timestamp", y=y_cols,
                  labels={"value": "dB", "variable": "指标",
                          "laeq_adjusted": "LAeq (校正)"},
                  title="声级时间历程")
    st.plotly_chart(fig, width="stretch")

    c = st.columns(2)
    with c[0]:
        fig = px.line(frame, x="timestamp", y=["lzpeak", "lcpeak", "lapeak"],
                      labels={"value": "dB", "variable": "峰值"},
                      title="峰值时间历程")
        st.plotly_chart(fig, width="stretch")
    with c[1]:
        dose_fields = ["dose_niosh", "dose_osha_pel",
                       "dose_osha_hca", "dose_eu_iso"]
        cumulative = _cumulative_dose_frame(frame, dose_fields)
        if cumulative is not None:
            dose_cols = [col for col in dose_fields if col in cumulative]
            fig = px.line(cumulative, x="timestamp", y=dose_cols,
                          labels={"value": "累计剂量 (%)", "variable": "标准"},
                          title="累计剂量")
            st.plotly_chart(fig, width="stretch")

    if has_adjusted:
        adjusted_fields = ["dose_niosh_adjusted", "dose_osha_pel_adjusted",
                           "dose_osha_hca_adjusted", "dose_eu_iso_adjusted"]
        adjusted_cumulative = _cumulative_dose_frame(frame, adjusted_fields)
        if adjusted_cumulative is not None:
            cols = [col for col in adjusted_fields
                    if col in adjusted_cumulative]
            fig = px.line(adjusted_cumulative, x="timestamp", y=cols,
                          labels={"value": "累计剂量 (%)", "variable": "标准"},
                          title="峰度校正后累计剂量")
            st.plotly_chart(fig, width="stretch")

    spectrum = _spectrum_frame(frame)
    if not spectrum.empty:
        fig = px.imshow(spectrum.T, aspect="auto", origin="lower",
                        labels={"x": "时间", "y": "频段", "color": "SPL (dB)"},
                        title="1/3 倍频程时间热力图")
        st.plotly_chart(fig, width="stretch")

    with st.expander("数据表 / 导出"):
        st.dataframe(frame, width="stretch")
        st.download_button(
            "导出本页 CSV", frame.to_csv(index=False).encode("utf-8-sig"),
            file_name=f"{channel}_history.csv", mime="text/csv")


# ---------------------------------------------------------------------------
# file-results tab
# ---------------------------------------------------------------------------
def render_file_results(client: ApiClient, channel: str) -> None:
    st.subheader("文件结果")
    st.caption(
        "本页“文件结果”每个文件/通道一行；下面还会显示该文件内部的 10 s 明细。"
        "若要看所有文件的 10 s 明细，请使用“历史数据”页。")
    c = st.columns(3)
    status = c[0].selectbox("处理状态", ["all", "done", "failed", "running", "pending"],
                            key="file_status")
    page_size = c[1].number_input("每页文件数", 10, 200, 50, step=10)
    page = c[2].number_input("页码", min_value=1, value=1, step=1)
    try:
        payload = client.file_results(
            channel=None if channel is None else channel,
            status=None if status == "all" else status,
            limit=int(page_size), offset=(int(page) - 1) * int(page_size),
            created_since=_run_started(client))
    except Exception as exc:
        st.error(f"文件结果加载失败：{exc}")
        return
    items = payload.get("items", [])
    total = int(payload.get("total", 0))
    if not items:
        st.info("暂无文件结果；开始监测并处理文件后会自动生成。")
        return
    st.caption(f"共 {total} 个文件，当前第 {page} 页")
    frame = pd.DataFrame(items)
    if "start_time_utc" in frame:
        frame["start_local"] = pd.to_datetime(
            frame["start_time_utc"], utc=True).dt.tz_convert(TZ).dt.strftime(
                "%Y-%m-%d %H:%M:%S")
    if "calibrated" in frame and "dose_niosh" in frame:
        frame.loc[~frame["calibrated"].eq(True), "dose_niosh"] = None
    table_cols = ["id", "file_name", "channel", "status", "duration_s", "level_unit",
                  "laeq", "lzpeak", "dose_niosh", "event_count",
                  "start_local", "error"]
    st.caption(f"开始时间和文件详情采用 {TZ} 时区。")
    st.dataframe(frame[[c for c in table_cols if c in frame]],
                 width="stretch")

    labels = {
        int(item["id"]): (
            f"{item['file_name']} | {item['channel']} | "
            f"{item['status']} | {item.get('laeq')}")
        for item in items
    }
    selected = st.selectbox("查看文件详情", list(labels), format_func=labels.get,
                           key="file_result_selected")
    detail = client.file_result(selected)
    c = st.columns(4)
    c[0].metric("LAeq", fmt(detail.get("laeq"), detail.get("level_unit") or "dB"))
    c[1].metric("LZpeak", fmt(detail.get("lzpeak")))
    c[2].metric("NIOSH 剂量", fmt(detail.get("dose_niosh") if detail.get("calibrated") else None, "%", 3))
    c[3].metric("事件数", str(detail.get("event_count", 0)))
    start_local = ""
    if detail.get("start_time_utc"):
        start_local = pd.to_datetime(
            detail["start_time_utc"], utc=True).tz_convert(TZ).strftime(
                "%Y-%m-%d %H:%M:%S")
    st.caption(
        f"{detail.get('file_path')} / {detail.get('sample_rate')} Hz / "
        f"{detail.get('status')} / 开始 {start_local} ({TZ}) / "
        f"{detail.get('processor_version')}")
    if detail.get("calibration"):
        with st.expander("处理该文件时的校准记录"):
            st.json(detail["calibration"])
    if detail.get("error"):
        st.error(detail["error"])

    try:
        metrics = client.file_result_metrics(selected)
    except Exception as exc:
        st.warning(f"文件时序数据不可用：{exc}")
        metrics = []
    mframe = _frame(metrics)
    if not mframe.empty:
        st.caption(f"该文件共有 {len(mframe)} 个 10 s 窗口；以下为文件内明细。")
        fig = px.line(mframe, x="timestamp", y=["laeq", "lceq", "laf", "las"],
                      labels={"value": "dB", "variable": "指标"},
                      title="文件内声级")
        st.plotly_chart(fig, width="stretch")
        c = st.columns(2)
        with c[0]:
            fig = px.line(mframe, x="timestamp", y=["lzpeak", "lcpeak"],
                          labels={"value": "dB", "variable": "峰值"},
                          title="文件内峰值")
            st.plotly_chart(fig, width="stretch")
        with c[1]:
            dose_cols = [col for col in ("dose_niosh", "dose_osha_pel",
                                         "dose_osha_hca", "dose_eu_iso")
                         if col in mframe and mframe[col].notna().any()]
            if dose_cols and detail.get("calibrated"):
                cumulative = mframe[["timestamp"] + dose_cols].copy()
                for col in dose_cols:
                    cumulative[col] = cumulative[col].fillna(0).cumsum()
                fig = px.line(cumulative, x="timestamp", y=dose_cols,
                              labels={"value": "累计剂量 (%)", "variable": "标准"},
                              title="文件内剂量")
                st.plotly_chart(fig, width="stretch")
        spectrum = _spectrum_frame(mframe)
        if not spectrum.empty:
            fig = px.imshow(spectrum.T, aspect="auto", origin="lower",
                            labels={"x": "时间", "y": "频段", "color": "SPL (dB)"},
                            title="文件频谱热力图")
            st.plotly_chart(fig, width="stretch")
        with st.expander("查看该文件的 10 s 明细表"):
            st.dataframe(mframe, width="stretch")

    try:
        events = client.file_result_events(selected)
    except Exception as exc:
        st.warning(f"文件事件不可用：{exc}")
        events = []
    if events:
        st.markdown("**文件事件**")
        st.dataframe(pd.DataFrame(events), width="stretch")
        for event in events:
            if event.get("audio_path"):
                try:
                    audio = client.event_audio(event["event_id"])
                    st.audio(io.BytesIO(audio), format="audio/wav")
                except Exception as exc:
                    st.caption(f"事件音频不可用：{exc}")
    else:
        st.caption("该文件没有事件")


# ---------------------------------------------------------------------------
# sessions tab
# ---------------------------------------------------------------------------
def render_sessions(client: ApiClient, channel: str) -> None:
    st.subheader("会话与事件")
    try:
        current = client.current_session(channel)
    except Exception:
        current = None
    if current:
        st.success(f"当前会话：{current['id']} / {current.get('channel')} / {current.get('profile')}")
    try:
        sessions = client.sessions(started_since=_run_started(client))
    except Exception as exc:
        st.error(f"会话列表加载失败：{exc}")
        return
    if not sessions:
        st.info("暂无会话；可在侧边栏新建会话或开始监测。")
        return

    labels = {
        s["id"]: f"{s['id'][:8]}… | {s.get('channel')} | {s.get('state')} | {s.get('start_time')}"
        for s in sessions
    }
    selected = st.selectbox("选择会话", list(labels), format_func=labels.get,
                            key="session_selected")
    selected_info = next((s for s in sessions if s["id"] == selected), {})
    st.json(selected_info)

    channel = selected_info["channel"]
    page = st.number_input("时序页码", 1, value=1, key=f"minutes_{selected}")
    try:
        payload = client.session_page(selected, channel, (page - 1) * 1000)
        metrics = payload["items"]
        st.caption(f"共 {payload['total']} 条分钟记录，每页最多 1000 条")
        _render_summary(payload)
    except Exception as exc:
        st.warning(f"会话时序数据不可用：{exc}")
        metrics = []
    frame = _frame(metrics)
    if not frame.empty:
        has_adjusted = (
            "laeq_adjusted" in frame.columns
            and frame["laeq_adjusted"].notna().any())
        y_cols = ["laeq", "lceq", "laf", "las"]
        if has_adjusted:
            y_cols.insert(1, "laeq_adjusted")
        st.markdown("**会话时间历程（按分钟）**")
        fig = px.line(frame, x="timestamp", y=y_cols,
                      labels={"value": "dB", "variable": "指标",
                              "laeq_adjusted": "LAeq (校正)"},
                      title="会话声级")
        st.plotly_chart(fig, width="stretch")
        c = st.columns(2)
        with c[0]:
            fig = px.line(frame, x="timestamp", y=["lzpeak", "lcpeak"],
                          labels={"value": "dB", "variable": "峰值"},
                          title="会话峰值")
            st.plotly_chart(fig, width="stretch")
        with c[1]:
            dose_fields = ["dose_niosh", "dose_osha_pel",
                           "dose_osha_hca", "dose_eu_iso"]
            cumulative = _cumulative_dose_frame(frame, dose_fields)
            if cumulative is not None:
                dose_cols = [col for col in dose_fields
                             if col in cumulative]
                fig = px.line(cumulative, x="timestamp", y=dose_cols,
                              labels={"value": "累计剂量 (%)", "variable": "标准"},
                              title="会话累计剂量")
                st.plotly_chart(fig, width="stretch")
        if has_adjusted:
            adjusted_fields = [
                "dose_niosh_adjusted", "dose_osha_pel_adjusted",
                "dose_osha_hca_adjusted", "dose_eu_iso_adjusted"]
            adjusted_cumulative = _cumulative_dose_frame(
                frame, adjusted_fields)
            if adjusted_cumulative is not None:
                cols = [col for col in adjusted_fields
                        if col in adjusted_cumulative]
                fig = px.line(adjusted_cumulative, x="timestamp", y=cols,
                              labels={"value": "累计剂量 (%)",
                                      "variable": "标准"},
                              title="会话峰度校正后累计剂量")
                st.plotly_chart(fig, width="stretch")
    else:
        st.info("该会话暂无时序数据")

    event_page = st.number_input("事件页码", 1, value=1, key=f"events_{selected}")
    try:
        payload = client.event_page(selected, channel, (event_page - 1) * 100)
        events = payload["items"]
        st.caption(f"共 {payload['total']} 条事件，每页最多 100 条")
    except Exception as exc:
        st.warning(f"事件加载失败：{exc}")
        events = []
    if not events:
        st.info("本页没有异常事件")
        return
    st.markdown("**异常事件**")
    st.dataframe(pd.DataFrame(events), width="stretch")
    labels = {
        e["event_id"]: (
            f"{e.get('start_time_utc')} | type={e.get('event_type')} | "
            f"severity={e.get('severity')} | {e.get('review_state', 'unreviewed')}")
        for e in events
    }
    event_id = st.selectbox("选择事件查看/审核", list(labels),
                            format_func=labels.get, key="event_selected")
    event = next((e for e in events if e["event_id"] == event_id), {})
    st.caption(
        f"{event.get('start_time_utc')} / type={event.get('event_type')} "
        f"/ severity={event.get('severity')} / {event.get('trigger_flags')} "
        f"/ review={event.get('review_state', 'unreviewed')}")
    note = st.text_input("审核备注", key="review_note_selected")
    review_cols = st.columns(3)
    if review_cols[0].button("确认事件", key="confirm_selected"):
        client.review_event(event["event_id"], "confirmed",
                            note=note, reviewer="operator")
        st.rerun()
    if review_cols[1].button("标记误报", key="false_selected"):
        client.review_event(event["event_id"], "false_positive",
                            note=note, reviewer="operator")
        st.rerun()
    if review_cols[2].button("重置审核", key="reset_selected"):
        client.review_event(event["event_id"], "unreviewed",
                            note=note, reviewer="operator")
        st.rerun()
    if event.get("reviewed_by"):
        st.caption(f"审核人：{event.get('reviewed_by')} / {event.get('reviewed_at')}")
    if event.get("audio_path"):
        try:
            audio = client.event_audio(event["event_id"])
            st.audio(io.BytesIO(audio), format="audio/wav")
            with st.expander("事件波形与频谱"):
                _render_event_audio(audio)
        except Exception as exc:
            st.caption(f"事件音频不可用：{exc}")


# ---------------------------------------------------------------------------
# system tab
# ---------------------------------------------------------------------------
def render_system(client: ApiClient, health: dict, retention: dict,
                  directory: str, role: str = "operator") -> None:
    st.subheader("系统状态")
    c = st.columns(4)
    c[0].metric("API", health.get("status", "?"))
    c[1].metric("全局备用校准", "是" if health.get("calibrated") else "否")
    c[2].metric("留存模式", health.get("retention_mode", "?"))
    c[3].metric("监控目录", "有效" if health.get("watch_dir_exists") else "无效")
    st.caption(f"监控目录：{health.get('watch_dir', directory)}")
    st.caption("文件自带的有效校准优先。原始数据按逻辑通道匹配，未设置的通道才使用全局记录。"
               "输入单位必须一致。每个文件采用的系数请在文件结果中核对。")
    try:
        monitor = client.monitor_config()
    except Exception:
        monitor = {}
    st.markdown("**监测状态**")
    st.json(monitor)

    st.markdown("**目录浏览 / 文件输入**")
    c = st.columns([3, 1])
    browse_path = c[0].text_input("目录路径", value=directory, key="system_dir")
    if c[1].button("列出子目录", width="stretch"):
        try:
            st.session_state["system_listing"] = client.list_dirs(browse_path)
        except Exception as exc:
            st.error(f"目录读取失败：{exc}")
    listing = st.session_state.get("system_listing")
    if listing:
        st.caption(f"路径：{listing.get('path')}")
        st.dataframe(pd.DataFrame(listing.get("dirs", [])), width="stretch")

    st.markdown("**处理任务**")
    try:
        jobs = client.jobs()
    except Exception as exc:
        st.warning(f"任务列表不可用：{exc}")
        jobs = []
    if jobs:
        st.dataframe(pd.DataFrame(jobs), width="stretch")
    else:
        st.caption("暂无任务记录")

    st.markdown("**系统异常**")
    try:
        events = client.system_events()
    except Exception as exc:
        st.warning(f"系统异常接口不可用：{exc}")
        events = []
    if events:
        st.dataframe(pd.DataFrame(events), width="stretch")
    else:
        st.caption("无")

    st.markdown("**留存策略 / 校准**")
    st.json(retention)
    scope = st.session_state.get("channel", "CH1")
    if st.checkbox("管理全局备用校准"):
        scope = None
    st.markdown(f"**校准范围 · {scope or '全局备用'}**")
    if notice := st.session_state.pop("calibration_notice", None):
        st.success(notice)
    try:
        history = client.calibration_history(scope)
        if history:
            st.caption("最近 20 个版本，首行为当前记录。麦克风编号用于追溯。")
            st.dataframe(pd.DataFrame(history), width="stretch")
        elif scope and health.get("calibrated"):
            st.caption("该通道没有专属校准，使用以下全局备用记录。")
            st.json(client.calibration())
        else:
            st.caption("尚未写入校准记录")
    except Exception as exc:
        st.warning(f"读取校准记录失败，{exc}")
    if role == "admin":
        if st.button("预览留存（不删除）"):
            try:
                st.json(client.retention_preview())
            except Exception as exc:
                st.error(f"留存预览失败：{exc}")

    can_calibrate = role in ("calibrator", "admin")
    if can_calibrate:
        st.markdown("**事件检测参数**")
        try:
            event_cfg = client.event_config()
        except Exception as exc:
            event_cfg = {}
            st.warning(f"事件参数读取失败：{exc}")
        with st.expander("阈值 / 前触发 / 后触发 / 最小间隔", expanded=False):
            with st.form("event_config_form"):
                c = st.columns(3)
                laf_minor = c[0].number_input("LAF 轻微阈值 (dB)", value=float(event_cfg.get("laf_minor_db", 85.0)), step=1.0)
                laf_moderate = c[1].number_input("LAF 中等阈值 (dB)", value=float(event_cfg.get("laf_moderate_db", 95.0)), step=1.0)
                laf_severe = c[2].number_input("LAF 严重阈值 (dB)", value=float(event_cfg.get("laf_severe_db", 110.0)), step=1.0)
                c = st.columns(3)
                impulse_minor = c[0].number_input("脉冲轻微阈值 (dB)", value=float(event_cfg.get("impulse_minor_db", 6.0)), step=0.5)
                impulse_severe = c[1].number_input("脉冲严重阈值 (dB)", value=float(event_cfg.get("impulse_severe_db", 12.0)), step=0.5)
                rise_minor = c[2].number_input("上升沿轻微阈值 (dB)", value=float(event_cfg.get("rise_minor_db", 10.0)), step=0.5)
                c = st.columns(3)
                rise_moderate = c[0].number_input("上升沿中等阈值 (dB)", value=float(event_cfg.get("rise_moderate_db", 15.0)), step=0.5)
                background_delta = c[1].number_input("背景差值阈值 (dB)", value=float(event_cfg.get("background_delta_db", 15.0)), step=0.5)
                peak_threshold = c[2].number_input("峰值过载阈值 (dB)", value=float(event_cfg.get("peak_threshold_db", 140.0)), step=1.0)
                c = st.columns(4)
                pre_s = c[0].number_input("事件前 (s)", value=float(event_cfg.get("pre_s", 5.0)), min_value=0.0, step=1.0)
                post_s = c[1].number_input("事件后 (s)", value=float(event_cfg.get("post_s", 10.0)), min_value=0.0, step=1.0)
                max_s = c[2].number_input("事件最长 (s)", value=float(event_cfg.get("max_s", 60.0)), min_value=1.0, step=1.0)
                min_gap_s = c[3].number_input("最小间隔 (s)", value=float(event_cfg.get("min_gap_s", 2.0)), min_value=0.0, step=0.5)
                if st.form_submit_button("保存事件参数"):
                    try:
                        client.update_event_config({
                            "laf_minor_db": laf_minor,
                            "laf_moderate_db": laf_moderate,
                            "laf_severe_db": laf_severe,
                            "impulse_minor_db": impulse_minor,
                            "impulse_severe_db": impulse_severe,
                            "rise_minor_db": rise_minor,
                            "rise_moderate_db": rise_moderate,
                            "background_delta_db": background_delta,
                            "peak_threshold_db": peak_threshold,
                            "pre_s": pre_s, "post_s": post_s,
                            "max_s": max_s, "min_gap_s": min_gap_s,
                        })
                        st.success("事件参数已保存，下一文件生效")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"保存事件参数失败：{exc}")

        st.markdown("**写入校准记录**")
        st.caption(
            "未校准时按原始数值相对 1 计算，只有归一化采样才能解释为数字满量程。dB SPL 参考声压固定为 20 µPa。"
            "原始信号请填写 Pa/输入单位。已带 Pa 的文件直接使用文件校准。")
        with st.expander("由 94/114 dB 校准器计算 Pa/单位", expanded=False):
            calc_c = st.columns(2)
            cal_level = calc_c[0].number_input(
                "校准器声压级 (dB SPL)", min_value=80.0, max_value=130.0,
                value=94.0, step=1.0, key="cal_level")
            cal_raw_rms = calc_c[1].number_input(
                "校准器原始 RMS（counts/其他单位）", min_value=1e-12,
                value=1.0, format="%.9f", key="cal_raw_rms")
            target_pa = 20e-6 * 10 ** (float(cal_level) / 20.0)
            st.code(
                f"目标声压 = {target_pa:.9f} Pa\n"
                f"Pa/单位 = 目标声压 / 原始RMS = {target_pa / float(cal_raw_rms):.9f}",
                language="text")
        with st.form(f"calibration_form_{scope}"):
            mic = st.text_input("麦克风序列号")
            c = st.columns(3)
            name = c[0].text_input("校准名称", value="cal-94dB")
            unit = c[1].selectbox("输入单位", ["counts", "V", "mV"])
            pa_per_unit = c[2].number_input(
                "Pa/单位", min_value=1e-12, value=1.0, format="%.12f")
            c = st.columns(3)
            offset_pa = c[0].number_input("偏置 (Pa)", value=0.0, format="%.6f")
            offset_db = c[1].number_input("偏置 (dB)", value=0.0, format="%.3f")
            certificate = c[2].text_input("证书/备注", value="")
            submitted = st.form_submit_button(f"保存并启用新版本 · {scope or '全局备用'}")
            if submitted:
                try:
                    saved = client.add_calibration({
                        "channel": scope, "microphone": mic.strip() or None,
                        "name": name, "unit": unit,
                        "pa_per_unit": pa_per_unit,
                        "offset_pa": offset_pa,
                        "offset_db": offset_db,
                        "calibrated": True,
                        "certificate": certificate,
                    })
                    st.session_state["calibration_notice"] = (
                        f"已保存校准 #{saved['id']}，重新排队 {saved['requeued_files']} 个文件。")
                    st.rerun()
                except Exception as exc:
                    st.error(f"保存校准失败：{exc}")
    else:
        st.info("事件阈值和校准写操作需要校准员/管理员角色。")

    with st.expander("原始健康检查 JSON"):
        st.json(health)


# ---------------------------------------------------------------------------
# page
# ---------------------------------------------------------------------------
def safe_page() -> None:
    st.set_page_config(page_title="噪声信息工具箱", page_icon="🔊", layout="wide")
    st.title("🔊 噪声信息工具箱")

    # Connection controls must be rendered before any API client is built, so
    # changing the URL/API key takes effect on the next Streamlit rerun.
    st.sidebar.header("后端连接")
    backend = st.sidebar.text_input(
        "后端 API 地址",
        value=os.getenv("NIT_BACKEND_URL", "http://127.0.0.1:8000"),
        key="backend_url_input")
    api_key = st.sidebar.text_input(
        "API Key（可选）", value=os.getenv("NIT_API_KEY", ""),
        type="password", key="api_key_input")
    client = ApiClient(backend, api_key or None)
    if st.sidebar.button("🩺 诊断后端", width="stretch"):
        try:
            ready = client.health()
            st.sidebar.success(
                f"API 正常；通道：{', '.join(ready.get('channels', [])) or '无'}")
        except Exception as exc:
            st.sidebar.error(f"连接失败：{exc}")

    try:
        health = client.health()
        channels = client.channels()
        role = client.whoami().get("role", "unknown")
    except Exception as exc:
        st.error(f"后端不可用：{exc}")
        st.info("请先启动 API，并确认上方后端地址和 API Key。")
        st.stop()
    st.sidebar.caption(f"当前角色：{role}")

    if health.get("directory_guard") == "unrestricted":
        st.warning(
            "目录白名单未配置（NIT_ALLOWED_WATCH_ROOTS）；仅建议用于本机调试，"
            "现场部署请限制可浏览/监控目录。")

    channel, compare_channels = render_sidebar(client, channels)

    try:
        retention = client.retention()
    except Exception:
        retention = {}

    if retention.get("mode") == "debug":
        st.info("调试模式：保留全部原始音频与事件音频，不执行删除。")
    st.caption("校准状态以各文件和窗口为准。相对读数不可用于剂量或合规判定。")

    pages = ["实时监控", "历史数据", "文件结果", "会话管理", "系统状态"]
    if hasattr(st, "segmented_control"):
        page = st.segmented_control("页面", pages, default="实时监控", key="page")
    else:  # pragma: no cover - older Streamlit fallback
        page = st.radio("页面", pages, horizontal=True, key="page")
    page = page or "实时监控"

    # Only the selected page is executed.  This avoids four eager API queries
    # on every rerun and keeps the live fragment responsive.
    if page == "实时监控":
        render_realtime(client, channel, compare_channels)
    elif page == "历史数据":
        render_history(client, channel, compare_channels)
    elif page == "文件结果":
        render_file_results(client, channel)
    elif page == "会话管理":
        render_sessions(client, channel)
    else:
        render_system(client, health, retention,
                      st.session_state.get("monitor_dir_input",
                                           health.get("watch_dir", "")), role)


def main() -> None:
    safe_page()


if __name__ == "__main__":
    main()
