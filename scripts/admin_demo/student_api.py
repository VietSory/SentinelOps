"""Standalone student-api demo service with Vietnamese academic portal UI."""

from __future__ import annotations

import argparse
import copy
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import sqlite3
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

from scripts.admin_demo.otel import (
    FaultController,
    OTelHttpEmitter,
    RequestTrace,
    now_ns,
    read_json_body,
    utc_now_iso,
)

SERVICE_NAME = "student-api"

_INITIAL_STUDENT = {
    "student_id": "SV2024001",
    "full_name": "Nguyễn Minh Anh",
    "program": "Kỹ thuật Phần mềm",
    "cohort": "K2024",
    "semester": "HK1 2026-2027",
}

_INITIAL_GRADES = [
    {"code": "INT201", "name": "Cấu trúc dữ liệu và Giải thuật", "credits": 3, "semester": "HK2 2025-2026", "score_10": 8.6, "letter": "A"},
    {"code": "INT204", "name": "Hệ quản trị Cơ sở dữ liệu", "credits": 3, "semester": "HK2 2025-2026", "score_10": 8.1, "letter": "B+"},
    {"code": "INT208", "name": "Mạng máy tính", "credits": 3, "semester": "HK2 2025-2026", "score_10": 7.8, "letter": "B"},
    {"code": "MAT202", "name": "Xác suất Thống kê", "credits": 3, "semester": "HK1 2025-2026", "score_10": 8.9, "letter": "A"},
    {"code": "INT105", "name": "Lập trình Hướng đối tượng", "credits": 4, "semester": "HK1 2025-2026", "score_10": 9.0, "letter": "A"},
]

_INITIAL_COURSES = [
    {"code": "INT301", "name": "Kiến trúc Phần mềm", "credits": 3, "schedule": "Thứ 2 (07:30 - 10:00)", "room": "B204", "seats_used": 41, "seats_max": 50, "enrolled": True},
    {"code": "INT305", "name": "Điện toán Đám mây", "credits": 3, "schedule": "Thứ 3 (13:30 - 16:00)", "room": "C102", "seats_used": 38, "seats_max": 45, "enrolled": False},
    {"code": "INT312", "name": "An toàn Thông tin", "credits": 3, "schedule": "Thứ 4 (09:30 - 12:00)", "room": "A305", "seats_used": 29, "seats_max": 40, "enrolled": False},
    {"code": "INT318", "name": "Kiểm thử Tự động", "credits": 2, "schedule": "Thứ 5 (13:30 - 15:30)", "room": "B108", "seats_used": 22, "seats_max": 35, "enrolled": True},
]


class StudentStore:
    """Synthetic records, with optional durable enrollment for Course Service."""

    def __init__(self, database: str | None = None) -> None:
        self._lock = threading.Lock()
        self.student = copy.deepcopy(_INITIAL_STUDENT)
        self.grades = copy.deepcopy(_INITIAL_GRADES)
        self.courses = copy.deepcopy(_INITIAL_COURSES)
        self.database = database
        if database:
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS courses (code TEXT PRIMARY KEY, enrolled INTEGER NOT NULL, seats_used INTEGER NOT NULL)")
                db.executemany("INSERT OR IGNORE INTO courses VALUES (:code, :enrolled, :seats_used)", self.courses)

    def _sync(self, db: sqlite3.Connection) -> None:
        rows = {code: (bool(enrolled), used) for code, enrolled, used in
                db.execute("SELECT code, enrolled, seats_used FROM courses")}
        for course in self.courses:
            course["enrolled"], course["seats_used"] = rows[course["code"]]

    def get_grades(self) -> dict[str, Any]:
        with self._lock:
            total_credits = sum(item["credits"] for item in self.grades)
            weighted = sum(item["score_10"] * item["credits"] for item in self.grades)
            gpa_10 = round(weighted / total_credits, 2) if total_credits else 0.0
            gpa_4 = round(gpa_10 * 0.4, 2)
            return {
                "service": SERVICE_NAME,
                "student": copy.deepcopy(self.student),
                "summary": {
                    "gpa_10": gpa_10,
                    "gpa_4": gpa_4,
                    "credits_completed": total_credits,
                    "course_count": len(self.grades),
                },
                "items": copy.deepcopy(self.grades),
                "at": utc_now_iso(),
            }

    def get_courses(self) -> dict[str, Any]:
        with self._lock:
            if self.database:
                with closing(sqlite3.connect(self.database)) as db:
                    self._sync(db)
            enrolled_credits = sum(c["credits"] for c in self.courses if c["enrolled"])
            return {
                "service": SERVICE_NAME,
                "semester": self.student["semester"],
                "enrolled_credits": enrolled_credits,
                "max_credits": 18,
                "items": copy.deepcopy(self.courses),
                "at": utc_now_iso(),
            }

    def update_enrollment(self, code: str, action: str) -> dict[str, Any]:
        if action not in ("enroll", "drop"):
            raise ValueError("action must be 'enroll' or 'drop'")
        code_norm = code.strip().upper()
        with self._lock:
            if not self.database:
                return self._apply(code_norm, action)
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                self._sync(db)
                result = self._apply(code_norm, action)
                db.execute("UPDATE courses SET enrolled=:enrolled, seats_used=:seats_used WHERE code=:code", result["course"])
                return result

    def _apply(self, code_norm: str, action: str) -> dict[str, Any]:
        target = next((c for c in self.courses if c["code"] == code_norm), None)
        if target is None:
            raise KeyError(f"Unknown course code: {code_norm}")
        if action == "enroll":
            if not target["enrolled"]:
                if target["seats_used"] >= target["seats_max"]:
                    raise RuntimeError(f"Học phần {code_norm} đã hết chỗ")
                target["enrolled"] = True
                target["seats_used"] += 1
        else:
            if target["enrolled"]:
                target["enrolled"] = False
                target["seats_used"] = max(0, target["seats_used"] - 1)
        enrolled_credits = sum(c["credits"] for c in self.courses if c["enrolled"])
        return {
            "service": SERVICE_NAME,
            "course": copy.deepcopy(target),
            "enrolled_credits": enrolled_credits,
            "at": utc_now_iso(),
        }


PORTAL_HTML = """<!doctype html>
<html lang="vi">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Cổng Sinh Viên — Xem điểm &amp; Đăng ký học phần</title>
  <style>
    :root {
      --color-primary: #1E3A5F;
      --color-on-primary: #FFFFFF;
      --color-secondary: #2563EB;
      --color-accent: #A16207;
      --color-bg: #F8FAFC;
      --color-fg: #0F172A;
      --color-card: #FFFFFF;
      --color-muted: #E9EEF5;
      --color-muted-fg: #475569;
      --color-border: #CBD5E1;
      --color-destructive: #DC2626;
      --color-success: #15803D;
      --color-success-bg: #ECFDF5;
      --color-error-bg: #FEF2F2;
      --radius: 8px;
      --font-sans: "Segoe UI", system-ui, -apple-system, Roboto, "Helvetica Neue", Arial, sans-serif;
      --font-serif: Georgia, "Times New Roman", Cambria, serif;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: var(--font-sans);
      font-size: 16px;
      line-height: 1.5;
      background: var(--color-bg);
      color: var(--color-fg);
    }
    .skip-link {
      position: absolute;
      left: -9999px;
      top: 0;
      background: var(--color-primary);
      color: var(--color-on-primary);
      padding: 8px 14px;
      z-index: 100;
    }
    .skip-link:focus { left: 12px; top: 12px; }
    :focus-visible {
      outline: 3px solid var(--color-secondary);
      outline-offset: 2px;
    }
    header {
      background: var(--color-primary);
      color: var(--color-on-primary);
      border-bottom: 3px solid var(--color-accent);
    }
    .container {
      max-width: 1120px;
      margin: 0 auto;
      padding: 0 20px;
    }
    .header-inner {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding: 18px 0;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .brand h1 {
      margin: 0;
      font-family: var(--font-serif);
      font-size: 1.5rem;
      font-weight: 700;
      letter-spacing: -0.01em;
    }
    .brand-sub {
      margin: 2px 0 0;
      font-size: 0.875rem;
      color: #DCE6F2;
    }
    .student-chip {
      background: rgba(255, 255, 255, 0.12);
      border: 1px solid rgba(255, 255, 255, 0.28);
      border-radius: var(--radius);
      padding: 8px 14px;
      font-size: 0.875rem;
    }
    main { padding: 24px 0 48px; }
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }
    .card {
      background: var(--color-card);
      border: 1px solid var(--color-border);
      border-radius: var(--radius);
      padding: 18px;
    }
    .kpi-label {
      font-size: 0.8125rem;
      font-weight: 600;
      color: var(--color-muted-fg);
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }
    .kpi-value {
      margin: 6px 0 0;
      font-size: 1.75rem;
      font-weight: 700;
      color: var(--color-primary);
      font-variant-numeric: tabular-nums;
    }
    .tabs {
      display: flex;
      gap: 8px;
      border-bottom: 1px solid var(--color-border);
      margin-bottom: 20px;
    }
    .tab-btn {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: transparent;
      border: none;
      border-bottom: 3px solid transparent;
      color: var(--color-muted-fg);
      font: inherit;
      font-weight: 600;
      padding: 12px 16px;
      cursor: pointer;
      transition: color 150ms ease, border-color 150ms ease;
    }
    .tab-btn:hover { color: var(--color-primary); }
    .tab-btn[aria-selected="true"] {
      color: var(--color-primary);
      border-bottom-color: var(--color-primary);
    }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      margin-bottom: 14px;
    }
    .toolbar h2 {
      margin: 0;
      font-family: var(--font-serif);
      font-size: 1.25rem;
      color: var(--color-fg);
    }
    label { font-size: 0.875rem; font-weight: 600; color: var(--color-muted-fg); }
    select {
      font: inherit;
      font-size: 0.9375rem;
      padding: 6px 10px;
      border: 1px solid var(--color-border);
      border-radius: 6px;
      background: var(--color-card);
      color: var(--color-fg);
      margin-left: 6px;
    }
    .banner {
      display: none;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 12px 14px;
      border-radius: var(--radius);
      margin-bottom: 16px;
      font-size: 0.9375rem;
      border: 1px solid var(--color-border);
    }
    .banner.show { display: flex; }
    .banner.error {
      background: var(--color-error-bg);
      border-color: #FCA5A5;
      color: #991B1B;
    }
    .banner.warning {
      background: #FFFBEB;
      border-color: #FCD34D;
      color: #92400E;
    }
    .banner.success {
      background: var(--color-success-bg);
      border-color: #86EFAC;
      color: #166534;
    }
    .table-wrap {
      overflow-x: auto;
      background: var(--color-card);
      border: 1px solid var(--color-border);
      border-radius: var(--radius);
    }
    table {
      width: 100%;
      border-collapse: collapse;
      min-width: 600px;
    }
    th, td {
      padding: 12px 14px;
      text-align: left;
      border-bottom: 1px solid var(--color-muted);
      font-size: 0.9375rem;
    }
    th {
      background: var(--color-muted);
      color: var(--color-fg);
      font-size: 0.8125rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.03em;
    }
    tbody tr:last-child td { border-bottom: none; }
    .num { text-align: right; font-variant-numeric: tabular-nums; }
    .badge {
      display: inline-block;
      padding: 2px 10px;
      border-radius: 999px;
      font-size: 0.8125rem;
      font-weight: 600;
    }
    .badge-ok { background: var(--color-success-bg); color: var(--color-success); }
    .badge-muted { background: var(--color-muted); color: var(--color-muted-fg); }
    .btn {
      font: inherit;
      font-size: 0.875rem;
      font-weight: 600;
      padding: 8px 14px;
      border-radius: 6px;
      border: 1px solid transparent;
      cursor: pointer;
      transition: background 150ms ease, opacity 150ms ease;
    }
    .btn:disabled { opacity: 0.55; cursor: not-allowed; }
    .btn-primary {
      background: var(--color-primary);
      color: var(--color-on-primary);
    }
    .btn-primary:hover:not(:disabled) { background: #162C49; }
    .btn-outline {
      background: var(--color-card);
      color: var(--color-destructive);
      border-color: #FCA5A5;
    }
    .btn-outline:hover:not(:disabled) { background: var(--color-error-bg); }
    .btn-retry {
      background: var(--color-card);
      color: var(--color-fg);
      border-color: var(--color-border);
    }
    footer {
      border-top: 1px solid var(--color-border);
      padding: 18px 0;
      font-size: 0.875rem;
      color: var(--color-muted-fg);
    }
    .hidden { display: none; }
    @media (prefers-reduced-motion: reduce) {
      * { transition: none !important; }
    }
    @media (max-width: 640px) {
      .header-inner { padding: 14px 0; }
      .brand h1 { font-size: 1.25rem; }
      main { padding: 18px 0 36px; }
    }
  </style>
</head>
<body>
  <a class="skip-link" href="#main-content">Chuyển đến nội dung chính</a>
  <header>
    <div class="container header-inner">
      <div class="brand">
        <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M22 10 12 5 2 10l10 5 10-5z"/>
          <path d="M6 12v5c3 3 9 3 12 0v-5"/>
        </svg>
        <div>
          <h1>Cổng Thông Tin Sinh Viên</h1>
          <p class="brand-sub">Dịch vụ demo độc lập · student-api</p>
        </div>
      </div>
      <div class="student-chip" id="student-chip">Đang tải hồ sơ sinh viên...</div>
    </div>
  </header>

  <main id="main-content" class="container">
    <section class="kpi-grid" aria-label="Tổng quan học tập">
      <div class="card">
        <div class="kpi-label">GPA tích lũy (Hệ 10)</div>
        <p class="kpi-value" id="kpi-gpa10">--</p>
      </div>
      <div class="card">
        <div class="kpi-label">GPA quy đổi (Hệ 4)</div>
        <p class="kpi-value" id="kpi-gpa4">--</p>
      </div>
      <div class="card">
        <div class="kpi-label">Tín chỉ đã tích lũy</div>
        <p class="kpi-value" id="kpi-credits">--</p>
      </div>
      <div class="card">
        <div class="kpi-label">Tín chỉ đang đăng ký</div>
        <p class="kpi-value" id="kpi-enrolled">--</p>
      </div>
    </section>

    <div id="status-banner" class="banner" role="status" aria-live="polite">
      <span id="status-text"></span>
      <button type="button" class="btn btn-retry" id="retry-btn">Thử lại</button>
    </div>

    <div class="tabs" role="tablist" aria-label="Chức năng học vụ">
      <button type="button" class="tab-btn" role="tab" id="tab-grades" aria-selected="true" aria-controls="panel-grades">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/>
          <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>
        </svg>
        Xem điểm
      </button>
      <button type="button" class="tab-btn" role="tab" id="tab-courses" aria-selected="false" aria-controls="panel-courses">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <rect x="3" y="4" width="18" height="18" rx="2"/>
          <line x1="16" y1="2" x2="16" y2="6"/>
          <line x1="8" y1="2" x2="8" y2="6"/>
          <line x1="3" y1="10" x2="21" y2="10"/>
        </svg>
        Đăng ký học phần
      </button>
    </div>

    <section id="panel-grades" role="tabpanel" aria-labelledby="tab-grades">
      <div class="toolbar">
        <h2>Bảng điểm học phần</h2>
        <div>
          <label for="semester-filter">Học kỳ</label>
          <select id="semester-filter">
            <option value="all">Tất cả học kỳ</option>
          </select>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Mã HP</th>
              <th>Tên học phần</th>
              <th>Học kỳ</th>
              <th class="num">Tín chỉ</th>
              <th class="num">Điểm hệ 10</th>
              <th>Điểm chữ</th>
            </tr>
          </thead>
          <tbody id="grades-tbody">
            <tr><td colspan="6">Đang tải bảng điểm...</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <section id="panel-courses" role="tabpanel" aria-labelledby="tab-courses" class="hidden">
      <div class="toolbar">
        <h2>Học phần mở đăng ký</h2>
        <span id="semester-label" class="badge badge-muted">HK1 2026-2027</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Mã HP</th>
              <th>Tên học phần</th>
              <th>Lịch học</th>
              <th>Phòng</th>
              <th class="num">TC</th>
              <th class="num">Sĩ số</th>
              <th>Trạng thái</th>
              <th>Thao tác</th>
            </tr>
          </thead>
          <tbody id="courses-tbody">
            <tr><td colspan="8">Đang tải danh sách học phần...</td></tr>
          </tbody>
        </table>
      </div>
    </section>
  </main>

  <footer>
    <div class="container">
      Dữ liệu mô phỏng cục bộ cho kiểm thử telemetry OpenTelemetry HTTP. Không kết nối hệ thống đào tạo thật.
    </div>
  </footer>

  <script>
    const state = {
      grades: [],
      courses: [],
      maxCredits: 18,
      mutating: false,
      coursesLocked: false,
      pendingEnroll: null,
      activeButtonCode: null,
      bannerType: "",
      bannerMessage: "",
    };
    const loadErrors = new Map();
    const RECONCILE_DELAYS_MS = [400, 700, 1000, 1500, 2000];
    let gradesSeq = 0;
    let coursesSeq = 0;
    let reconcileToken = 0;
    let reconcileTimer = null;
    const banner = document.getElementById("status-banner");
    const statusText = document.getElementById("status-text");
    const retryBtn = document.getElementById("retry-btn");

    function showBanner(type, message, showRetry) {
      state.bannerType = type;
      state.bannerMessage = message;
      banner.setAttribute("role", type === "error" || type === "warning" ? "alert" : "status");
      banner.className = "banner show " + type;
      statusText.textContent = message;
      retryBtn.style.display = showRetry ? "inline-block" : "none";
    }
    function clearBanner() {
      state.bannerType = "";
      state.bannerMessage = "";
      banner.setAttribute("role", "status");
      banner.className = "banner";
      statusText.textContent = "";
    }

    function cancelReconcile() {
      reconcileToken += 1;
      if (reconcileTimer !== null) {
        clearTimeout(reconcileTimer);
        reconcileTimer = null;
      }
    }

    function waitMs(ms, token) {
      return new Promise(resolve => {
        reconcileTimer = setTimeout(() => {
          reconcileTimer = null;
          resolve(token === reconcileToken);
        }, ms);
      });
    }

    function friendlyFetchError(err, fallback) {
      const msg = err && typeof err.message === "string" ? err.message : "";
      if ((err && err.name === "TypeError") || /failed to fetch|networkerror|load failed/i.test(msg)) {
        return "Không kết nối được tới máy chủ. Vui lòng kiểm tra mạng và thử lại.";
      }
      if (err && err.name === "SyntaxError") {
        return "Phản hồi máy chủ không hợp lệ. Vui lòng thử lại.";
      }
      return msg || fallback;
    }

    function setCourseButtonsDisabled(disabled) {
      document.querySelectorAll("#courses-tbody button[data-code]").forEach(btn => {
        btn.disabled = disabled;
        if (disabled && state.activeButtonCode === btn.dataset.code) {
          btn.setAttribute("aria-busy", "true");
        } else {
          btn.removeAttribute("aria-busy");
        }
      });
    }

    function setPanelError(panel, message) {
      const body = document.getElementById(panel + "-tbody");
      body.replaceChildren();
      const cell = body.insertRow().insertCell();
      cell.colSpan = panel === "grades" ? 6 : 8;
      cell.textContent = message;
      const counters = panel === "grades" ? ["gpa10", "gpa4", "credits"] : ["enrolled"];
      counters.forEach(id => { document.getElementById("kpi-" + id).textContent = "--"; });
      loadErrors.set(panel, message);
    }

    function setTab(name) {
      const isGrades = name === "grades";
      if (!isGrades && state.pendingEnroll) {
        showBanner("warning", state.pendingEnroll.message || "", true);
      } else if (loadErrors.has(name)) {
        showBanner("error", loadErrors.get(name), true);
      } else if (state.bannerType === "error" || state.bannerType === "warning") {
        clearBanner();
      }
      document.getElementById("tab-grades").setAttribute("aria-selected", String(isGrades));
      document.getElementById("tab-courses").setAttribute("aria-selected", String(!isGrades));
      document.getElementById("panel-grades").classList.toggle("hidden", !isGrades);
      document.getElementById("panel-courses").classList.toggle("hidden", isGrades);
    }

    function renderGrades() {
      const filter = document.getElementById("semester-filter").value;
      const rows = filter === "all" ? state.grades : state.grades.filter(g => g.semester === filter);
      const tbody = document.getElementById("grades-tbody");
      if (!rows.length) {
        tbody.innerHTML = '<tr><td colspan="6">Không có điểm cho học kỳ đã chọn.</td></tr>';
        return;
      }
      tbody.innerHTML = rows.map(g => `
        <tr>
          <td><strong>${g.code}</strong></td>
          <td>${g.name}</td>
          <td>${g.semester}</td>
          <td class="num">${g.credits}</td>
          <td class="num">${g.score_10.toFixed(1)}</td>
          <td><span class="badge badge-ok">${g.letter}</span></td>
        </tr>`).join("");
    }

    function renderCourses() {
      const tbody = document.getElementById("courses-tbody");
      const locked = state.mutating || state.coursesLocked;
      tbody.innerHTML = state.courses.map(c => {
        const statusBadge = c.enrolled
          ? '<span class="badge badge-ok">Đã đăng ký</span>'
          : '<span class="badge badge-muted">Chưa đăng ký</span>';
        const btnClass = c.enrolled ? "btn btn-outline" : "btn btn-primary";
        const btnText = c.enrolled ? "Hủy đăng ký" : "Đăng ký";
        const action = c.enrolled ? "drop" : "enroll";
        const disabledAttr = locked ? " disabled" : "";
        const busyAttr = locked && state.activeButtonCode === c.code ? ' aria-busy="true"' : "";
        return `
          <tr>
            <td><strong>${c.code}</strong></td>
            <td>${c.name}</td>
            <td>${c.schedule}</td>
            <td>${c.room}</td>
            <td class="num">${c.credits}</td>
            <td class="num">${c.seats_used}/${c.seats_max}</td>
            <td>${statusBadge}</td>
            <td><button type="button" class="${btnClass}" data-code="${c.code}" data-action="${action}"${disabledAttr}${busyAttr}>${btnText}</button></td>
          </tr>`;
      }).join("");
      tbody.querySelectorAll("button[data-code]").forEach(btn => {
        btn.addEventListener("click", () => handleEnroll(btn));
      });
    }

    async function loadGrades() {
      const seq = ++gradesSeq;
      const res = await fetch("/v1/student/grades");
      if (!res.ok) throw new Error("Không tải được bảng điểm (HTTP " + res.status + ").");
      const data = await res.json();
      if (seq !== gradesSeq) return false;
      state.grades = data.items;
      document.getElementById("student-chip").textContent =
        data.student.student_id + " · " + data.student.full_name + " (" + data.student.program + ")";
      document.getElementById("kpi-gpa10").textContent = data.summary.gpa_10.toFixed(2);
      document.getElementById("kpi-gpa4").textContent = data.summary.gpa_4.toFixed(2);
      document.getElementById("kpi-credits").textContent = String(data.summary.credits_completed);

      const select = document.getElementById("semester-filter");
      const semesters = [...new Set(data.items.map(g => g.semester))];
      select.innerHTML = '<option value="all">Tất cả học kỳ</option>' +
        semesters.map(s => `<option value="${s}">${s}</option>`).join("");
      renderGrades();
      loadErrors.delete("grades");
      return true;
    }

    async function loadCourses() {
      const seq = ++coursesSeq;
      const res = await fetch("/v1/student/courses");
      if (!res.ok) throw new Error("Không tải được học phần (HTTP " + res.status + ").");
      const data = await res.json();
      if (seq !== coursesSeq) return false;
      state.courses = data.items;
      state.maxCredits = data.max_credits;
      document.getElementById("semester-label").textContent = data.semester;
      document.getElementById("kpi-enrolled").textContent = data.enrolled_credits + "/" + data.max_credits;
      renderCourses();
      loadErrors.delete("courses");
      return true;
    }

    function matchesPending(pending) {
      const course = state.courses.find(c => c.code === pending.code);
      return Boolean(course && course.enrolled === pending.expectedEnrolled);
    }

    function showPendingWarning(pending, message) {
      pending.message = message;
      showBanner("warning", message, true);
    }

    async function reconcileEnroll(pending, token) {
      let sawFreshGet = false;
      let lastMessage = "";
      for (const delay of RECONCILE_DELAYS_MS) {
        if (!(await waitMs(delay, token))) return;
        try {
          const applied = await loadCourses();
          if (token !== reconcileToken) return;
          if (!applied) continue;
          sawFreshGet = true;
          if (matchesPending(pending)) {
            state.pendingEnroll = null;
            state.coursesLocked = false;
            state.activeButtonCode = null;
            renderCourses();
            showBanner("success", "Đã xác nhận " + pending.verb + " học phần " + pending.code + ".", false);
            return;
          }
        } catch (err) {
          if (token !== reconcileToken) return;
          lastMessage = friendlyFetchError(err, "Chưa tải lại được danh sách học phần.");
        }
      }
      if (token !== reconcileToken) return;
      state.activeButtonCode = null;
      setCourseButtonsDisabled(true);
      retryBtn.disabled = false;
      if (sawFreshGet) {
        showPendingWarning(
          pending,
          "Chưa ghi nhận thay đổi cho học phần " + pending.code + " sau khi đối soát. Không tự gửi lại yêu cầu; vui lòng bấm Thử lại để kiểm tra trước khi thao tác tiếp."
        );
      } else {
        const detail = lastMessage || "Chưa tải lại được danh sách học phần.";
        showPendingWarning(
          pending,
          "Chưa xác định được kết quả " + pending.verb + " học phần " + pending.code + " (" + detail + "). Không tự gửi lại yêu cầu; vui lòng bấm Thử lại."
        );
      }
    }

    async function handleEnroll(btn) {
      if (state.mutating || state.coursesLocked) return;
      cancelReconcile();
      const code = btn.dataset.code;
      const action = btn.dataset.action;
      const expectedEnrolled = action === "enroll";
      const verb = expectedEnrolled ? "đăng ký" : "hủy đăng ký";
      const doneVerb = expectedEnrolled ? "Đã đăng ký" : "Đã hủy đăng ký";
      const pending = { code, action, expectedEnrolled, verb, doneVerb, mode: "uncertain" };

      state.mutating = true;
      state.activeButtonCode = code;
      retryBtn.disabled = true;
      setCourseButtonsDisabled(true);
      clearBanner();

      let postOk = false;
      let uncertain = false;
      let errorMessage = "";
      try {
        const res = await fetch("/v1/student/enroll", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code, action }),
        });
        const data = await res.json().catch(() => null);
        if (res.ok) {
          postOk = true;
        } else if (res.status === 504 || res.status === 502 || res.status >= 500) {
          uncertain = true;
          errorMessage = res.status === 504
            ? "hết thời gian chờ phản hồi"
            : "lỗi máy chủ (HTTP " + res.status + ")";
        } else {
          errorMessage = (data && data.message) || ("Yêu cầu thất bại (HTTP " + res.status + ").");
        }
      } catch (err) {
        uncertain = true;
        errorMessage = friendlyFetchError(err, "mất kết nối khi gửi yêu cầu");
      } finally {
        state.mutating = false;
      }

      if (postOk) {
        pending.mode = "confirmed";
        try {
          const applied = await loadCourses();
          if (applied) {
            state.pendingEnroll = null;
            state.coursesLocked = false;
            state.activeButtonCode = null;
            renderCourses();
            showBanner("success", doneVerb + " học phần " + code + ".", false);
          }
        } catch (err) {
          const msg = friendlyFetchError(err, "Chưa tải lại được danh sách học phần.");
          state.pendingEnroll = pending;
          state.coursesLocked = true;
          state.activeButtonCode = null;
          setPanelError("courses", doneVerb + " học phần " + code + ", nhưng chưa tải lại được danh sách. " + msg);
          showPendingWarning(
            pending,
            doneVerb + " học phần " + code + ", nhưng chưa tải lại được danh sách (" + msg + "). Vui lòng bấm Thử lại để cập nhật."
          );
        }
        retryBtn.disabled = false;
        return;
      }

      if (uncertain) {
        const token = reconcileToken;
        state.pendingEnroll = pending;
        state.coursesLocked = true;
        setCourseButtonsDisabled(true);
        retryBtn.disabled = false;
        showPendingWarning(
          pending,
          "Chưa xác định được kết quả " + verb + " học phần " + code + " (" + errorMessage + "). Đang kiểm tra lại trạng thái, không tự gửi lại yêu cầu."
        );
        await reconcileEnroll(pending, token);
        return;
      }

      state.pendingEnroll = null;
      state.coursesLocked = false;
      state.activeButtonCode = null;
      setCourseButtonsDisabled(false);
      retryBtn.disabled = false;
      showBanner("error", errorMessage, true);
    }

    async function loadAll() {
      cancelReconcile();
      const pending = state.pendingEnroll;
      const gSeqBefore = gradesSeq + 1;
      const cSeqBefore = coursesSeq + 1;
      clearBanner();
      retryBtn.disabled = true;
      const results = await Promise.allSettled([loadGrades(), loadCourses()]);
      const gradesCurrent = gradesSeq === gSeqBefore;
      const coursesCurrent = coursesSeq === cSeqBefore;
      if (!gradesCurrent && !coursesCurrent) return;

      if (gradesCurrent) {
        if (results[0].status === "rejected") {
          setPanelError("grades", friendlyFetchError(results[0].reason, "Không tải được bảng điểm."));
        }
        document.getElementById("semester-filter").disabled = results[0].status === "rejected";
      }

      if (coursesCurrent) {
        if (results[1].status === "rejected") {
          const msg = friendlyFetchError(results[1].reason, "Không tải được học phần.");
          if (pending) {
            state.coursesLocked = true;
            const prefix = pending.mode === "confirmed"
              ? pending.doneVerb + " học phần " + pending.code + ", nhưng chưa tải lại được danh sách. "
              : "Chưa xác định được kết quả " + pending.verb + " học phần " + pending.code + ". ";
            setPanelError("courses", prefix + msg);
            showPendingWarning(pending, prefix + msg + " Vui lòng bấm Thử lại.");
          } else {
            setPanelError("courses", msg);
          }
        } else if (pending) {
          const matched = matchesPending(pending);
          state.pendingEnroll = null;
          state.coursesLocked = false;
          state.activeButtonCode = null;
          renderCourses();
          if (matched) {
            showBanner("success", pending.doneVerb + " học phần " + pending.code + ".", false);
          } else {
            showBanner(
              "warning",
              "Đã tải lại trạng thái mới nhất: chưa ghi nhận " + pending.verb + " học phần " + pending.code + ".",
              false
            );
          }
        }
      }

      retryBtn.disabled = false;
      if (coursesCurrent && pending && results[1].status === "rejected") {
        return;
      }
      if (loadErrors.size) {
        const combined = [...new Set(loadErrors.values())].join(" ");
        showBanner("error", combined, true);
      }
    }

    document.getElementById("tab-grades").addEventListener("click", () => setTab("grades"));
    document.getElementById("tab-courses").addEventListener("click", () => setTab("courses"));
    document.getElementById("semester-filter").addEventListener("change", renderGrades);
    retryBtn.addEventListener("click", loadAll);
    loadAll();
  </script>
</body>
</html>
"""


_ROUTES = {
    "student-api": {
        ("GET", "/v1/student/grades"): ("grade-service", "/v1/grades"),
        ("GET", "/v1/student/courses"): ("course-service", "/v1/courses"),
        ("POST", "/v1/student/enroll"): ("course-service", "/v1/courses/enroll"),
    },
    "course-service": {
        ("GET", "/v1/courses"): ("course-service", "/v1/courses"),
        ("POST", "/v1/courses/enroll"): ("course-service", "/v1/courses/enroll"),
    },
    "tuition-service": {("GET", "/v1/tuition/estimate"): ("course-service", "/v1/courses")},
    "grade-service": {("GET", "/v1/grades"): ("grade-service", "/v1/grades")},
}


def _forward(port: int, peer: str, method: str, route: str, payload: dict, trace: RequestTrace):
    client_id = secrets.token_hex(8)
    headers = {
        "traceparent": f"00-{trace.trace_id}-{client_id}-{trace.flags}",
        "Content-Type": "application/json",
    }
    start = now_ns()
    try:
        with closing(HTTPConnection("127.0.0.1", port, timeout=3)) as conn:
            conn.request(method, route, json.dumps(payload) if method == "POST" else None, headers)
            response = conn.getresponse()
            status, body = response.status, json.loads(response.read())
    except TimeoutError:
        status, body = 504, {"error": "downstream_timeout"}
    except (OSError, HTTPException, ValueError):
        status, body = 502, {"error": "downstream_unavailable"}
    trace.child(client_id, f"{method} {route}", start, {
        "peer.service": peer, "http.request.method": method, "http.route": route,
        "http.response.status_code": status,
    }, status)
    return status, body


def make_handler(
    store: StudentStore,
    emitter: OTelHttpEmitter,
    faults: FaultController,
    ports: dict[str, int],
) -> type[BaseHTTPRequestHandler]:
    service = emitter.service_name

    class StudentHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            self._send_bytes(status, "application/json; charset=utf-8", json.dumps(payload, ensure_ascii=False).encode())

        def _execute(self, route: str, payload: dict, trace: RequestTrace) -> tuple[int, dict]:
            fault, delay = faults.maybe_inject(route)
            if delay:
                time.sleep(delay / 1000)
            if fault:
                return fault, {
                    "error": "service_unavailable", "service": service, "at": utc_now_iso(),
                    "message": f"Lỗi {fault} cục bộ do chế độ kiểm thử kích hoạt",
                }
            peer, path = _ROUTES[service][self.command, route]
            if peer in ports:
                status, result = _forward(ports[peer], peer, self.command, path, payload, trace)
                if service != "tuition-service":
                    return status, result
                if status != 200:
                    return status, {"service": service, "error": "courses_unavailable"}
                credits = result.get("enrolled_credits") if isinstance(result, dict) else None
                if type(credits) is not int or credits < 0:
                    return 502, {"service": service, "error": "invalid_course_data"}
                return 200, {"service": service, "credits": credits, "amount_vnd": credits * 450_000}
            if path == "/v1/grades":
                return 200, store.get_grades()

            start = now_ns()
            try:
                if self.command == "POST":
                    body = store.update_enrollment(str(payload.get("code", "")), str(payload.get("action", "enroll")))
                else:
                    body = store.get_courses()
            except KeyError as exc:
                return 404, {"error": "not_found", "message": str(exc)}
            except (ValueError, RuntimeError) as exc:
                return 400, {"error": "invalid_request", "message": str(exc)}
            except sqlite3.Error:
                return 500, {"error": "database_error"}
            if store.database:
                operation = "UPDATE" if self.command == "POST" else "SELECT"
                trace.child(secrets.token_hex(8), f"{operation} courses", start, {
                    "db.system.name": "sqlite", "db.operation.name": operation,
                }, 200)
            return 200, body

        def _dispatch(self, payload: dict) -> None:
            parsed = urlparse(self.path)
            route = parsed.path
            if (self.command, route) in _ROUTES[service]:
                with emitter.request():
                    start = now_ns()
                    trace = RequestTrace(self.headers.get("traceparent", ""))
                    status, body = self._execute(route, payload, trace)
                    if "service" in body and status == 200:
                        body["service"] = service
                    end = now_ns()
                    try:
                        self._send_json(status, body)
                    finally:
                        emitter.record(method=self.command, route=route, status=status, start_ns=start, end_ns=end, trace=trace)
            elif self.command == "GET" and route == "/" and service == SERVICE_NAME:
                self._send_bytes(200, "text/html; charset=utf-8", PORTAL_HTML.encode())
            elif route == "/_demo/fault":
                self._send_json(200, faults.update(payload) if self.command == "POST" else faults.snapshot())
            elif self.command == "GET" and route == "/_demo/health":
                self._send_json(200, {"service": service})
            elif self.command == "GET" and route == "/_demo/telemetry":
                limit = int(parse_qs(parsed.query).get("limit", ["50"])[0])
                self._send_json(200, emitter.recent(limit=limit))
            elif self.command == "POST" and route == "/_demo/telemetry-control":
                if set(payload) != {"drop_traces"} or type(payload["drop_traces"]) is not bool:
                    raise ValueError("drop_traces must be boolean")
                emitter.set_drop_traces(payload["drop_traces"])
                self._send_json(200, payload)
            elif self.command == "GET" and route == "/_demo/flush":
                self._send_json(200 if emitter.flush() else 503, emitter.recent(limit=1))
            else:
                self._send_json(404, {"error": "not_found"})

        def do_GET(self) -> None:
            try:
                self._dispatch(read_json_body(self.headers, self.rfile) if self.command == "POST" else {})
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": "invalid_request", "message": str(exc)})

        do_POST = do_GET

    return StudentHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8101,
    otlp_endpoint: str | None = None,
    *,
    service: str = SERVICE_NAME,
    course_port: int | None = None,
    grade_port: int | None = None,
    database: str | None = None,
) -> tuple[ThreadingHTTPServer, OTelHttpEmitter, FaultController]:
    ports = {}
    if service == "tuition-service":
        if not course_port or not 1 <= course_port <= 65535 or grade_port is not None:
            raise ValueError("Tuition Service requires only --course-port")
        ports = {"course-service": course_port}
    elif (course_port is None) != (grade_port is None):
        raise ValueError("Specify both downstream ports or neither")
    elif course_port is not None and grade_port is not None:
        if service != SERVICE_NAME or not all(1 <= number <= 65535 for number in (course_port, grade_port)):
            raise ValueError("Invalid downstream configuration")
        ports = {"course-service": course_port, "grade-service": grade_port}
    if database == ":memory:":
        raise ValueError("Course Service requires a SQLite file path")
    if (service == "course-service") != bool(database):
        raise ValueError("Only course-service requires --database")
    store = StudentStore(database)
    emitter = OTelHttpEmitter(service, otlp_endpoint=otlp_endpoint)
    faults = FaultController()
    server = ThreadingHTTPServer((host, port), make_handler(store, emitter, faults, ports))
    return server, emitter, faults


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a local academic demo service")
    parser.add_argument("--service", choices=tuple(_ROUTES), default=SERVICE_NAME)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8101)
    parser.add_argument("--course-port", type=int)
    parser.add_argument("--grade-port", type=int)
    parser.add_argument("--database")
    parser.add_argument("--otlp-endpoint", default=os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"))
    args = parser.parse_args()
    server, _, _ = create_server(**vars(args))
    print(f"{args.service} listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
