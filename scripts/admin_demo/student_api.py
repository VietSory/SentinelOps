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
  <title>Cổng Thông Tin Đào Tạo — Trường Đại học Công nghệ &amp; Khoa học</title>
  <style>
    :root {
      --navy-950: #0B192C;
      --navy-900: #10243D;
      --navy-800: #173254;
      --navy-700: #21446E;
      --teal-700: #0F766E;
      --teal-600: #0D9488;
      --teal-500: #14B8A6;
      --teal-100: #CCFBF1;
      --teal-50: #F0FDFA;
      --gold-400: #D4A853;
      --canvas: #F4F7FA;
      --surface: #FFFFFF;
      --surface-subtle: #F8FAFC;
      --ink: #0F172A;
      --ink-secondary: #334155;
      --ink-muted: #475569;
      --border: #DCE4EE;
      --border-strong: #C5D1DF;
      --success: #0F766E;
      --success-bg: #ECFDF5;
      --success-border: #99F6E4;
      --warning: #92400E;
      --warning-bg: #FFFBEB;
      --warning-border: #FCD34D;
      --danger: #B91C1C;
      --danger-bg: #FEF2F2;
      --danger-border: #FECACA;
      --sidebar-w: 272px;
      --radius-sm: 6px;
      --radius-md: 10px;
      --radius-lg: 14px;
      --shadow-xs: 0 1px 2px rgba(11, 25, 44, 0.05);
      --shadow-sm: 0 4px 12px rgba(11, 25, 44, 0.06);
      --font-sans: "Segoe UI", system-ui, -apple-system, Roboto, "Helvetica Neue", Arial, sans-serif;
      --font-serif: Cambria, "Times New Roman", serif;
    }

    *, *::before, *::after { box-sizing: border-box; }
    html, body { margin: 0; padding: 0; }
    body {
      font-family: var(--font-sans);
      font-size: 15px;
      line-height: 1.5;
      background: var(--canvas);
      color: var(--ink);
      -webkit-font-smoothing: antialiased;
    }

    .skip-link {
      position: absolute;
      left: -9999px;
      top: 0;
      background: var(--teal-700);
      color: #FFFFFF;
      padding: 10px 16px;
      border-radius: 0 0 var(--radius-sm) 0;
      font-weight: 600;
      z-index: 1000;
      text-decoration: none;
    }
    .skip-link:focus { left: 0; top: 0; }

    :focus-visible {
      outline: 3px solid var(--teal-500);
      outline-offset: 2px;
    }

    .shell {
      display: flex;
      min-height: 100dvh;
      width: 100%;
    }

    /* Dark navy academic sidebar */
    .sidebar {
      position: fixed;
      inset: 0 auto 0 0;
      width: var(--sidebar-w);
      background: linear-gradient(180deg, var(--navy-950) 0%, var(--navy-900) 100%);
      color: #E2E8F0;
      display: flex;
      flex-direction: column;
      border-right: 1px solid rgba(255, 255, 255, 0.07);
      z-index: 40;
      transition: transform 220ms cubic-bezier(0.22, 1, 0.36, 1);
    }

    .sidebar-brand {
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 22px 20px 18px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.08);
    }
    .crest {
      width: 42px;
      height: 42px;
      flex: 0 0 42px;
    }
    .brand-copy { min-width: 0; }
    .brand-univ {
      margin: 0;
      font-family: var(--font-serif);
      font-size: 0.9375rem;
      font-weight: 700;
      line-height: 1.25;
      color: #FFFFFF;
      letter-spacing: 0.01em;
    }
    .brand-portal {
      margin: 3px 0 0;
      font-size: 0.75rem;
      color: #94A3B8;
      letter-spacing: 0.02em;
    }

    .sidebar-close {
      display: none;
      margin-left: auto;
      background: transparent;
      border: 1px solid rgba(255, 255, 255, 0.2);
      color: #E2E8F0;
      width: 36px;
      height: 36px;
      border-radius: var(--radius-sm);
      cursor: pointer;
      align-items: center;
      justify-content: center;
    }

    .sidebar-section-label {
      margin: 22px 20px 8px;
      font-size: 0.6875rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: #7C92AD;
    }

    .nav-tabs {
      display: flex;
      flex-direction: column;
      gap: 4px;
      padding: 0 12px;
    }
    .tab-btn {
      position: relative;
      display: flex;
      align-items: center;
      gap: 12px;
      width: 100%;
      padding: 11px 14px;
      background: transparent;
      border: none;
      border-radius: var(--radius-sm);
      color: #CBD5E1;
      font: inherit;
      font-size: 0.9375rem;
      font-weight: 500;
      text-align: left;
      cursor: pointer;
      min-height: 44px;
      transition: background 160ms ease, color 160ms ease;
    }
    .tab-btn svg {
      flex: 0 0 18px;
      opacity: 0.85;
    }
    .tab-btn:hover {
      background: rgba(255, 255, 255, 0.07);
      color: #FFFFFF;
    }
    .tab-btn[aria-selected="true"] {
      background: rgba(20, 184, 166, 0.14);
      color: #FFFFFF;
      font-weight: 600;
    }
    .tab-btn[aria-selected="true"]::before {
      content: "";
      position: absolute;
      left: 0;
      top: 8px;
      bottom: 8px;
      width: 3px;
      border-radius: 0 3px 3px 0;
      background: var(--teal-500);
    }
    .tab-btn[aria-selected="true"] svg {
      color: var(--teal-500);
      opacity: 1;
    }

    .sidebar-term {
      margin: 22px 16px 0;
      padding: 14px;
      border-radius: var(--radius-md);
      background: rgba(255, 255, 255, 0.05);
      border: 1px solid rgba(255, 255, 255, 0.09);
    }
    .sidebar-term-label {
      font-size: 0.6875rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.07em;
      color: #8CA2BD;
    }
    .sidebar-term-value {
      margin: 4px 0 0;
      font-size: 0.9375rem;
      font-weight: 600;
      color: #FFFFFF;
    }
    .sidebar-term-meta {
      margin: 2px 0 0;
      font-size: 0.78125rem;
      color: #94A3B8;
    }

    .sidebar-footer {
      margin-top: auto;
      padding: 16px;
      border-top: 1px solid rgba(255, 255, 255, 0.08);
    }
    .profile-card {
      display: flex;
      align-items: center;
      gap: 11px;
      padding: 10px 12px;
      border-radius: var(--radius-md);
      background: rgba(255, 255, 255, 0.04);
    }
    .avatar {
      width: 38px;
      height: 38px;
      flex: 0 0 38px;
      border-radius: 50%;
      background: var(--teal-700);
      border: 1px solid rgba(20, 184, 166, 0.5);
      color: #FFFFFF;
      font-weight: 700;
      font-size: 0.8125rem;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      letter-spacing: 0.02em;
    }
    .profile-meta { min-width: 0; }
    .profile-name {
      margin: 0;
      font-size: 0.84375rem;
      font-weight: 600;
      color: #FFFFFF;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .profile-sub {
      margin: 1px 0 0;
      font-size: 0.75rem;
      color: #94A3B8;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .sidebar-backdrop {
      display: none;
      position: fixed;
      inset: 0;
      background: rgba(11, 25, 44, 0.52);
      z-index: 30;
    }
    .sidebar-backdrop.open { display: block; }

    /* Workspace column */
    .workspace {
      flex: 1;
      margin-left: var(--sidebar-w);
      display: flex;
      flex-direction: column;
      min-width: 0;
    }

    .topbar {
      background: var(--surface);
      border-bottom: 1px solid var(--border);
      position: sticky;
      top: 0;
      z-index: 20;
    }
    .topbar-inner {
      max-width: 1160px;
      margin: 0 auto;
      padding: 14px 28px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
    }
    .topbar-left {
      display: flex;
      align-items: center;
      gap: 12px;
      min-width: 0;
    }
    .menu-btn {
      display: none;
      background: var(--surface);
      border: 1px solid var(--border-strong);
      color: var(--navy-900);
      width: 40px;
      height: 40px;
      border-radius: var(--radius-sm);
      cursor: pointer;
      align-items: center;
      justify-content: center;
      flex: 0 0 40px;
    }
    .menu-btn:hover { background: var(--surface-subtle); }
    .page-heading { min-width: 0; }
    .page-eyebrow {
      margin: 0;
      font-size: 0.75rem;
      font-weight: 600;
      color: var(--teal-700);
      letter-spacing: 0.03em;
    }
    .page-title {
      margin: 1px 0 0;
      font-family: var(--font-serif);
      font-size: 1.375rem;
      font-weight: 700;
      color: var(--navy-950);
      line-height: 1.25;
      letter-spacing: -0.01em;
    }

    .student-chip {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 7px 13px;
      border-radius: 999px;
      background: var(--surface-subtle);
      border: 1px solid var(--border);
      color: var(--ink-secondary);
      font-size: 0.8125rem;
      font-weight: 500;
      max-width: 100%;
      overflow-wrap: anywhere;
    }

    main {
      flex: 1;
      width: 100%;
      max-width: 1160px;
      margin: 0 auto;
      padding: 26px 28px 44px;
    }

    /* KPI row */
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }
    .kpi-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      padding: 18px 20px;
      box-shadow: var(--shadow-xs);
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      position: relative;
      overflow: hidden;
    }
    .kpi-card::after {
      content: "";
      position: absolute;
      inset: 0 0 auto 0;
      height: 3px;
      background: var(--navy-800);
      opacity: 0.85;
    }
    .kpi-card.accent::after {
      background: var(--teal-600);
    }
    .kpi-top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
    }
    .kpi-label {
      font-size: 0.78125rem;
      font-weight: 600;
      color: var(--ink-muted);
      letter-spacing: 0.02em;
    }
    .kpi-icon {
      width: 30px;
      height: 30px;
      border-radius: var(--radius-sm);
      background: var(--teal-50);
      color: var(--teal-700);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      flex: 0 0 30px;
    }
    .kpi-value {
      margin: 10px 0 0;
      font-size: 1.875rem;
      font-weight: 700;
      color: var(--navy-950);
      line-height: 1.15;
      font-variant-numeric: tabular-nums;
      letter-spacing: -0.02em;
    }
    .kpi-note {
      margin: 6px 0 0;
      font-size: 0.78125rem;
      color: var(--ink-muted);
    }
    .progress-track {
      margin-top: 10px;
      width: 100%;
      height: 6px;
      border-radius: 999px;
      background: #E2E8F0;
      overflow: hidden;
    }
    .progress-fill {
      height: 100%;
      width: 0%;
      border-radius: 999px;
      background: var(--teal-600);
      transition: width 240ms ease;
    }

    /* Status / reconciliation banner */
    .banner {
      display: none;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      padding: 13px 16px;
      border-radius: var(--radius-md);
      margin-bottom: 20px;
      font-size: 0.90625rem;
      line-height: 1.45;
      border: 1px solid var(--border);
      box-shadow: var(--shadow-xs);
    }
    .banner.show { display: flex; }
    .banner.error {
      background: var(--danger-bg);
      border-color: var(--danger-border);
      color: var(--danger);
    }
    .banner.warning {
      background: var(--warning-bg);
      border-color: var(--warning-border);
      color: var(--warning);
    }
    .banner.success {
      background: var(--success-bg);
      border-color: var(--success-border);
      color: var(--success);
    }

    /* Content panel card */
    .panel-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius-lg);
      box-shadow: var(--shadow-xs);
      overflow: hidden;
    }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 14px;
      padding: 18px 22px;
      border-bottom: 1px solid var(--border);
      background: var(--surface);
    }
    .toolbar h2 {
      margin: 0;
      font-family: var(--font-serif);
      font-size: 1.1875rem;
      font-weight: 700;
      color: var(--navy-950);
    }
    .toolbar-sub {
      margin: 2px 0 0;
      font-size: 0.8125rem;
      color: var(--ink-muted);
    }
    .filter-group {
      display: flex;
      align-items: center;
      gap: 8px;
    }
    label {
      font-size: 0.84375rem;
      font-weight: 600;
      color: var(--ink-secondary);
    }
    select {
      font: inherit;
      font-size: 0.875rem;
      font-weight: 500;
      padding: 8px 12px;
      border: 1px solid var(--border-strong);
      border-radius: var(--radius-sm);
      background: var(--surface);
      color: var(--ink);
      min-height: 40px;
      cursor: pointer;
    }
    select:disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }

    .table-wrap {
      overflow-x: auto;
      width: 100%;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      min-width: 680px;
    }
    thead th {
      padding: 12px 18px;
      text-align: left;
      background: var(--surface-subtle);
      color: var(--ink-muted);
      font-size: 0.75rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      border-bottom: 1px solid var(--border);
      white-space: nowrap;
    }
    tbody td {
      padding: 14px 18px;
      text-align: left;
      border-bottom: 1px solid #EDF2F7;
      font-size: 0.90625rem;
      color: var(--ink-secondary);
      vertical-align: middle;
    }
    tbody tr:last-child td { border-bottom: none; }
    tbody tr:hover td { background: #F9FBFD; }

    .course-code {
      display: inline-block;
      padding: 3px 8px;
      border-radius: 5px;
      background: #EDF2F7;
      color: var(--navy-900);
      font-size: 0.8125rem;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      letter-spacing: 0.02em;
    }
    .course-name {
      color: var(--ink);
      font-weight: 600;
    }
    .num {
      text-align: right;
      font-variant-numeric: tabular-nums;
    }
    .nowrap { white-space: nowrap; }
    .seat-cell {
      white-space: nowrap;
    }
    .seat-bar {
      margin-top: 4px;
      width: 68px;
      margin-left: auto;
      height: 4px;
      border-radius: 999px;
      background: #E2E8F0;
      overflow: hidden;
    }
    .seat-fill {
      height: 100%;
      background: var(--navy-700);
      border-radius: 999px;
    }
    .seat-fill.high { background: var(--teal-600); }

    .badge {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 0.78125rem;
      font-weight: 600;
      white-space: nowrap;
    }
    .badge-ok {
      background: var(--success-bg);
      color: var(--success);
      border: 1px solid var(--success-border);
    }
    .badge-navy {
      background: #EEF3F8;
      color: var(--navy-900);
      border: 1px solid #CFDCE9;
    }
    .badge-muted {
      background: #F1F5F9;
      color: var(--ink-muted);
      border: 1px solid #E2E8F0;
    }
    .badge-term {
      background: var(--teal-50);
      color: var(--teal-700);
      border: 1px solid #99F6E4;
      padding: 5px 12px;
      font-size: 0.8125rem;
    }

    .btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      font: inherit;
      font-size: 0.84375rem;
      font-weight: 600;
      padding: 8px 14px;
      min-height: 36px;
      border-radius: var(--radius-sm);
      border: 1px solid transparent;
      cursor: pointer;
      white-space: nowrap;
      transition: background 150ms ease, border-color 150ms ease, color 150ms ease, opacity 150ms ease;
    }
    .btn:disabled {
      opacity: 0.5;
      cursor: not-allowed;
    }
    .btn-primary {
      background: var(--teal-700);
      color: #FFFFFF;
    }
    .btn-primary:hover:not(:disabled) {
      background: #115E59;
    }
    .btn-outline {
      background: var(--surface);
      color: var(--danger);
      border-color: var(--danger-border);
    }
    .btn-outline:hover:not(:disabled) {
      background: var(--danger-bg);
    }
    .btn-retry {
      background: var(--surface);
      color: var(--ink);
      border-color: var(--border-strong);
      flex: 0 0 auto;
    }
    .btn-retry:hover:not(:disabled) {
      background: var(--surface-subtle);
    }

    .portal-footer {
      border-top: 1px solid var(--border);
      background: var(--surface);
      padding: 16px 28px;
      font-size: 0.8125rem;
      color: var(--ink-muted);
    }
    .portal-footer-inner {
      max-width: 1160px;
      margin: 0 auto;
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 8px;
    }

    .hidden { display: none; }

    @media (prefers-reduced-motion: reduce) {
      * { transition: none !important; animation: none !important; }
    }

    @media (max-width: 1024px) {
      .sidebar {
        transform: translateX(-100%);
        box-shadow: none;
      }
      .sidebar.open {
        transform: translateX(0);
        box-shadow: 0 12px 32px rgba(11, 25, 44, 0.35);
      }
      .sidebar-close { display: inline-flex; }
      .menu-btn { display: inline-flex; }
      .workspace { margin-left: 0; }
      .topbar-inner { padding: 12px 18px; }
      main { padding: 20px 18px 36px; }
      .portal-footer { padding: 14px 18px; }
      .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    }

    @media (max-width: 600px) {
      .topbar-inner {
        flex-wrap: wrap;
        align-items: center;
      }
      .student-chip {
        width: 100%;
        border-radius: var(--radius-sm);
        font-size: 0.78125rem;
      }
      .page-title { font-size: 1.1875rem; }
      .kpi-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 10px;
      }
      .kpi-card { padding: 14px; }
      .kpi-value { font-size: 1.5rem; }
      .kpi-icon { display: none; }
      .toolbar { padding: 14px 16px; }
      .banner {
        flex-direction: column;
        align-items: flex-start;
      }
      .btn { min-height: 40px; }
    }
  </style>
</head>
<body>
  <a class="skip-link" href="#main-content">Chuyển đến nội dung chính</a>
  <div class="shell">
    <div id="sidebar-backdrop" class="sidebar-backdrop" aria-hidden="true"></div>
    <aside id="sidebar" class="sidebar" aria-label="Điều hướng cổng đào tạo">
      <div class="sidebar-brand">
        <svg class="crest" viewBox="0 0 48 48" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
          <path d="M24 3L6 10.5V22.5C6 33.4 13.7 42.1 24 45C34.3 42.1 42 33.4 42 22.5V10.5L24 3Z" fill="#173254" stroke="#D4A853" stroke-width="2"/>
          <path d="M24 8.5L10.5 14V22.2C10.5 30.3 16.2 37.2 24 39.7C31.8 37.2 37.5 30.3 37.5 22.2V14L24 8.5Z" stroke="#14B8A6" stroke-width="1.2" opacity="0.8"/>
          <path d="M16 20.5C18.5 19.2 21.5 19.2 24 20.8C26.5 19.2 29.5 19.2 32 20.5V30.5C29.5 29.2 26.5 29.2 24 30.8C21.5 29.2 18.5 29.2 16 30.5V20.5Z" fill="#F0FDFA" fill-opacity="0.12" stroke="#F0FDFA" stroke-width="1.6" stroke-linejoin="round"/>
          <line x1="24" y1="20.8" x2="24" y2="30.8" stroke="#14B8A6" stroke-width="1.5"/>
          <path d="M24 12.2L25.5 15.6L29.1 16L26.3 18.2L27.1 21.7L24 19.8L20.9 21.7L21.7 18.2L18.9 16L22.5 15.6L24 12.2Z" fill="#D4A853"/>
        </svg>
        <div class="brand-copy">
          <p class="brand-univ">Đại học Công nghệ &amp; Khoa học</p>
          <p class="brand-portal">Cổng thông tin Đào tạo</p>
        </div>
        <button type="button" id="sidebar-close" class="sidebar-close" aria-label="Đóng thanh điều hướng">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
            <line x1="18" y1="6" x2="6" y2="18"/>
            <line x1="6" y1="6" x2="18" y2="18"/>
          </svg>
        </button>
      </div>

      <p class="sidebar-section-label">Học vụ</p>
      <div class="nav-tabs" role="tablist" aria-label="Chức năng học vụ">
        <button type="button" class="tab-btn" role="tab" id="tab-grades" aria-selected="true" aria-controls="panel-grades">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/>
            <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>
          </svg>
          Xem điểm
        </button>
        <button type="button" class="tab-btn" role="tab" id="tab-courses" aria-selected="false" aria-controls="panel-courses">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <rect x="3" y="4" width="18" height="18" rx="2"/>
            <line x1="16" y1="2" x2="16" y2="6"/>
            <line x1="8" y1="2" x2="8" y2="6"/>
            <line x1="3" y1="10" x2="21" y2="10"/>
          </svg>
          Đăng ký học phần
        </button>
      </div>

      <div class="sidebar-term">
        <div class="sidebar-term-label">Học kỳ hiện tại</div>
        <p class="sidebar-term-value" id="sidebar-semester">--</p>
        <p class="sidebar-term-meta" id="sidebar-cohort">Hệ chính quy</p>
      </div>

      <div class="sidebar-footer">
        <!-- account-nav -->
        <div class="profile-card">
          <div class="avatar" id="profile-avatar" aria-hidden="true">SV</div>
          <div class="profile-meta">
            <p class="profile-name" id="profile-name">Đang tải...</p>
            <p class="profile-sub" id="profile-sub">Hồ sơ sinh viên</p>
          </div>
        </div>
      </div>
    </aside>

    <div class="workspace">
      <header class="topbar">
        <div class="topbar-inner">
          <div class="topbar-left">
            <button type="button" id="menu-btn" class="menu-btn" aria-label="Mở thanh điều hướng" aria-controls="sidebar" aria-expanded="false">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
                <line x1="3" y1="6" x2="21" y2="6"/>
                <line x1="3" y1="12" x2="21" y2="12"/>
                <line x1="3" y1="18" x2="21" y2="18"/>
              </svg>
            </button>
            <div class="page-heading">
              <p class="page-eyebrow">Phòng Đào tạo</p>
              <h1 class="page-title">Cổng Thông Tin Sinh Viên</h1>
            </div>
          </div>
          <div class="student-chip" id="student-chip">Đang tải hồ sơ sinh viên...</div>
        </div>
      </header>

      <main id="main-content">
        <section class="kpi-grid" aria-label="Tổng quan học tập">
          <div class="kpi-card accent">
            <div class="kpi-top">
              <div class="kpi-label">GPA tích lũy (Hệ 10)</div>
              <span class="kpi-icon" aria-hidden="true">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M12 20V10"/><path d="M18 20V4"/><path d="M6 20v-6"/>
                </svg>
              </span>
            </div>
            <p class="kpi-value" id="kpi-gpa10">--</p>
            <p class="kpi-note">Trung bình tích lũy có trọng số</p>
          </div>
          <div class="kpi-card">
            <div class="kpi-top">
              <div class="kpi-label">GPA quy đổi (Hệ 4)</div>
              <span class="kpi-icon" aria-hidden="true">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <circle cx="12" cy="8" r="6"/><path d="M15.477 12.89 17 22l-5-3-5 3 1.523-9.11"/>
                </svg>
              </span>
            </div>
            <p class="kpi-value" id="kpi-gpa4">--</p>
            <p class="kpi-note">Thang điểm quy đổi 4.00</p>
          </div>
          <div class="kpi-card">
            <div class="kpi-top">
              <div class="kpi-label">Tín chỉ đã tích lũy</div>
              <span class="kpi-icon" aria-hidden="true">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>
                </svg>
              </span>
            </div>
            <p class="kpi-value" id="kpi-credits">--</p>
            <p class="kpi-note" id="kpi-course-count">Học phần đã hoàn thành</p>
          </div>
          <div class="kpi-card accent">
            <div class="kpi-top">
              <div class="kpi-label">Tín chỉ đang đăng ký</div>
              <span class="kpi-icon" aria-hidden="true">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/>
                  <rect x="8" y="2" width="8" height="4" rx="1"/>
                </svg>
              </span>
            </div>
            <p class="kpi-value" id="kpi-enrolled">--</p>
            <div class="progress-track" aria-hidden="true">
              <div class="progress-fill" id="kpi-enrolled-bar"></div>
            </div>
          </div>
        </section>

        <div id="status-banner" class="banner" role="status" aria-live="polite">
          <span id="status-text"></span>
          <button type="button" class="btn btn-retry" id="retry-btn">Thử lại</button>
        </div>

        <section id="panel-grades" class="panel-card" role="tabpanel" aria-labelledby="tab-grades">
          <div class="toolbar">
            <div>
              <h2>Bảng điểm học phần</h2>
              <p class="toolbar-sub">Kết quả học tập chính thức theo từng học kỳ</p>
            </div>
            <div class="filter-group">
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

        <section id="panel-courses" class="panel-card hidden" role="tabpanel" aria-labelledby="tab-courses">
          <div class="toolbar">
            <div>
              <h2>Học phần mở đăng ký</h2>
              <p class="toolbar-sub">Theo dõi sĩ số và đăng ký học phần trong kỳ</p>
            </div>
            <span id="semester-label" class="badge badge-term">--</span>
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

      <footer class="portal-footer">
        <div class="portal-footer-inner">
          <span>© 2026 Trường Đại học Công nghệ &amp; Khoa học — Phòng Đào tạo</span>
          <span>Cổng thông tin học vụ dành cho sinh viên</span>
        </div>
      </footer>
    </div>
  </div>

  <script>
    const state = {
      grades: [],
      courses: [],
      maxCredits: 18,
      busy: false,
      pending: null,
      bannerType: "",
    };
    const loadErrors = new Map();
    // Cover the demo's maximum 10 s course delay after the 3 s proxy timeout.
    const RECONCILE_DELAYS_MS = [400, 700, 1000, 1500, 2000, 2200];
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const banner = document.getElementById("status-banner");
    const statusText = document.getElementById("status-text");
    const retryBtn = document.getElementById("retry-btn");
    const sidebar = document.getElementById("sidebar");
    const sidebarBackdrop = document.getElementById("sidebar-backdrop");
    const menuBtn = document.getElementById("menu-btn");
    const sidebarClose = document.getElementById("sidebar-close");

    function setDrawerOpen(open) {
      sidebar.classList.toggle("open", open);
      sidebarBackdrop.classList.toggle("open", open);
      menuBtn.setAttribute("aria-expanded", String(open));
      if (!open && window.innerWidth <= 1024) {
        menuBtn.focus();
      }
    }

    function showBanner(type, message, showRetry) {
      state.bannerType = type;
      banner.setAttribute("role", type === "error" || type === "warning" ? "alert" : "status");
      banner.className = "banner show " + type;
      statusText.textContent = message;
      retryBtn.style.display = showRetry ? "inline-flex" : "none";
    }
    function clearBanner() {
      state.bannerType = "";
      banner.setAttribute("role", "status");
      banner.className = "banner";
      statusText.textContent = "";
    }

    function friendlyFetchError(err, fallback) {
      const msg = err && typeof err.message === "string" ? err.message : "";
      if (err && err.name === "AbortError") {
        return "Hết thời gian chờ phản hồi từ máy chủ.";
      }
      if ((err && err.name === "TypeError") || /failed to fetch|networkerror|load failed/i.test(msg)) {
        return "Không kết nối được tới máy chủ. Vui lòng kiểm tra mạng và thử lại.";
      }
      if (err && err.name === "SyntaxError") {
        return "Phản hồi máy chủ không hợp lệ. Vui lòng thử lại.";
      }
      return msg || fallback;
    }

    async function fetchJson(url, options = {}, timeoutMs = 5000) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        const res = await fetch(url, { ...options, signal: controller.signal });
        const data = await res.json().catch(() => null);
        return { res, data };
      } finally {
        clearTimeout(timer);
      }
    }

    function setCourseButtonsDisabled(disabled, busyCode = null) {
      document.querySelectorAll("#courses-tbody button[data-code]").forEach(btn => {
        btn.disabled = disabled;
        if (disabled && busyCode === btn.dataset.code) {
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
      if (panel === "courses") {
        document.getElementById("kpi-enrolled-bar").style.width = "0%";
      }
      loadErrors.set(panel, message);
    }

    function setTab(name) {
      const isGrades = name === "grades";
      if (!isGrades && state.pending) {
        showBanner("warning", state.pending.message, true);
      } else if (loadErrors.has(name)) {
        showBanner("error", loadErrors.get(name), true);
      } else if (state.bannerType === "error" || state.bannerType === "warning") {
        clearBanner();
      }
      document.getElementById("tab-grades").setAttribute("aria-selected", String(isGrades));
      document.getElementById("tab-courses").setAttribute("aria-selected", String(!isGrades));
      document.getElementById("panel-grades").classList.toggle("hidden", !isGrades);
      document.getElementById("panel-courses").classList.toggle("hidden", isGrades);
      if (sidebar.classList.contains("open")) {
        setDrawerOpen(false);
      }
    }

    function gradeBadgeClass(letter) {
      if (typeof letter === "string" && letter.startsWith("A")) return "badge badge-ok";
      return "badge badge-navy";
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
          <td><span class="course-code">${g.code}</span></td>
          <td class="course-name">${g.name}</td>
          <td class="nowrap">${g.semester}</td>
          <td class="num">${g.credits}</td>
          <td class="num"><strong>${g.score_10.toFixed(1)}</strong></td>
          <td><span class="${gradeBadgeClass(g.letter)}">${g.letter}</span></td>
        </tr>`).join("");
    }

    function renderCourses() {
      const tbody = document.getElementById("courses-tbody");
      const locked = state.busy || Boolean(state.pending);
      tbody.innerHTML = state.courses.map(c => {
        const statusBadge = c.enrolled
          ? '<span class="badge badge-ok">Đã đăng ký</span>'
          : '<span class="badge badge-muted">Chưa đăng ký</span>';
        const btnClass = c.enrolled ? "btn btn-outline" : "btn btn-primary";
        const btnText = c.enrolled ? "Hủy đăng ký" : "Đăng ký";
        const action = c.enrolled ? "drop" : "enroll";
        const pct = c.seats_max > 0 ? Math.min(100, Math.round((c.seats_used / c.seats_max) * 100)) : 0;
        const fillClass = pct >= 85 ? "seat-fill high" : "seat-fill";
        return `
          <tr>
            <td><span class="course-code">${c.code}</span></td>
            <td class="course-name">${c.name}</td>
            <td>${c.schedule}</td>
            <td>${c.room}</td>
            <td class="num">${c.credits}</td>
            <td class="num seat-cell">
              ${c.seats_used}/${c.seats_max}
              <div class="seat-bar" aria-hidden="true"><div class="${fillClass}" style="width:${pct}%"></div></div>
            </td>
            <td>${statusBadge}</td>
            <td><button type="button" class="${btnClass}" data-code="${c.code}" data-action="${action}"${locked ? " disabled" : ""}>${btnText}</button></td>
          </tr>`;
      }).join("");
      tbody.querySelectorAll("button[data-code]").forEach(btn => {
        btn.addEventListener("click", () => handleEnroll(btn));
      });
    }

    async function loadGrades() {
      const { res, data } = await fetchJson("/v1/student/grades");
      if (!res.ok) throw new Error("Không tải được bảng điểm (HTTP " + res.status + ").");
      if (!data) throw new SyntaxError("invalid JSON");
      state.grades = data.items;
      const stu = data.student;
      document.getElementById("student-chip").textContent =
        stu.student_id + " · " + stu.full_name + " (" + stu.program + ")";
      document.getElementById("profile-name").textContent = stu.full_name;
      document.getElementById("profile-sub").textContent = stu.student_id + " · " + stu.cohort;
      const initials = stu.full_name.trim().split(/\\s+/).slice(-2).map(w => w[0]).join("").toUpperCase() || "SV";
      document.getElementById("profile-avatar").textContent = initials;
      if (stu.semester) {
        document.getElementById("sidebar-semester").textContent = stu.semester;
      }
      if (stu.cohort) {
        document.getElementById("sidebar-cohort").textContent = "Khóa " + stu.cohort + " · " + stu.program;
      }
      document.getElementById("kpi-gpa10").textContent = data.summary.gpa_10.toFixed(2);
      document.getElementById("kpi-gpa4").textContent = data.summary.gpa_4.toFixed(2);
      document.getElementById("kpi-credits").textContent = String(data.summary.credits_completed);
      document.getElementById("kpi-course-count").textContent =
        data.summary.course_count + " học phần đã hoàn thành";

      const select = document.getElementById("semester-filter");
      const semesters = [...new Set(data.items.map(g => g.semester))];
      select.innerHTML = '<option value="all">Tất cả học kỳ</option>' +
        semesters.map(s => `<option value="${s}">${s}</option>`).join("");
      renderGrades();
      loadErrors.delete("grades");
    }

    async function loadCourses() {
      const { res, data } = await fetchJson("/v1/student/courses");
      if (!res.ok) throw new Error("Không tải được học phần (HTTP " + res.status + ").");
      if (!data) throw new SyntaxError("invalid JSON");
      state.courses = data.items;
      state.maxCredits = data.max_credits;
      document.getElementById("semester-label").textContent = data.semester;
      document.getElementById("sidebar-semester").textContent = data.semester;
      document.getElementById("kpi-enrolled").textContent = data.enrolled_credits + "/" + data.max_credits;
      const pct = data.max_credits > 0 ? Math.min(100, Math.round((data.enrolled_credits / data.max_credits) * 100)) : 0;
      document.getElementById("kpi-enrolled-bar").style.width = pct + "%";
      renderCourses();
      loadErrors.delete("courses");
    }

    const matchesPending = p => state.courses.some(c => c.code === p.code && c.enrolled === p.expected);

    async function reconcileEnroll(pending) {
      let sawFreshGet = false;
      let lastDetail = "";
      for (const delay of RECONCILE_DELAYS_MS) {
        await sleep(delay);
        try {
          await loadCourses();
          sawFreshGet = true;
          if (matchesPending(pending)) {
            state.pending = null;
            showBanner("success", pending.doneVerb + " học phần " + pending.code + ".", false);
            return;
          }
        } catch (err) {
          lastDetail = friendlyFetchError(err, "Chưa tải lại được danh sách học phần.");
        }
      }
      pending.message = sawFreshGet
        ? "Chưa ghi nhận thay đổi cho học phần " + pending.code + " sau khi đối soát. Bấm Thử lại để kiểm tra trước khi thao tác tiếp."
        : "Chưa xác định được kết quả " + pending.verb + " học phần " + pending.code + " (" + lastDetail + "). Bấm Thử lại để kiểm tra trạng thái.";
      showBanner("warning", pending.message, true);
    }

    async function handleEnroll(btn) {
      if (state.busy || Boolean(state.pending)) return;
      const code = btn.dataset.code;
      const action = btn.dataset.action;
      const expected = action === "enroll";
      const verb = expected ? "đăng ký" : "hủy đăng ký";
      const doneVerb = expected ? "Đã đăng ký" : "Đã hủy đăng ký";
      const pending = { code, expected, verb, doneVerb, message: "" };

      state.busy = true;
      retryBtn.disabled = true;
      setCourseButtonsDisabled(true, code);
      clearBanner();

      try {
        let postOk = false;
        let uncertain = false;
        let errorMessage = "";
        try {
          const { res, data } = await fetchJson("/v1/student/enroll", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code, action }),
          });
          if (res.ok) {
            postOk = true;
          } else if (res.status >= 500) {
            uncertain = true;
            errorMessage = res.status === 504 ? "hết thời gian chờ phản hồi" : "lỗi máy chủ (HTTP " + res.status + ")";
          } else {
            errorMessage = (data && data.message) || ("Yêu cầu thất bại (HTTP " + res.status + ").");
          }
        } catch (err) {
          uncertain = true;
          errorMessage = friendlyFetchError(err, "mất kết nối khi gửi yêu cầu");
        }

        if (postOk) {
          try {
            await loadCourses();
            state.pending = null;
            showBanner("success", doneVerb + " học phần " + code + ".", false);
          } catch (err) {
            const msg = friendlyFetchError(err, "Chưa tải lại được danh sách học phần.");
            pending.message = doneVerb + " học phần " + code + ", nhưng chưa tải lại được danh sách (" + msg + "). Vui lòng bấm Thử lại để cập nhật.";
            state.pending = pending;
            setPanelError("courses", pending.message);
            showBanner("warning", pending.message, true);
          }
          return;
        }

        if (uncertain) {
          pending.message = "Chưa xác định được kết quả " + verb + " học phần " + code + " (" + errorMessage + "). Đang kiểm tra lại trạng thái, không tự gửi lại yêu cầu.";
          state.pending = pending;
          showBanner("warning", pending.message, true);
          await reconcileEnroll(pending);
          return;
        }

        state.pending = null;
        showBanner("error", errorMessage, true);
      } finally {
        state.busy = false;
        retryBtn.disabled = false;
        setCourseButtonsDisabled(Boolean(state.pending));
      }
    }

    async function loadAll() {
      if (state.busy) return;
      state.busy = true;
      retryBtn.disabled = true;
      setCourseButtonsDisabled(true);
      clearBanner();

      try {
        const pending = state.pending;
        const results = await Promise.allSettled([loadGrades(), loadCourses()]);
        if (results[0].status === "rejected") {
          setPanelError("grades", friendlyFetchError(results[0].reason, "Không tải được bảng điểm."));
        }
        document.getElementById("semester-filter").disabled = results[0].status === "rejected";

        if (results[1].status === "rejected") {
          const msg = friendlyFetchError(results[1].reason, "Không tải được học phần.");
          if (pending) {
            setPanelError("courses", pending.message);
            showBanner("warning", pending.message, true);
            return;
          }
          setPanelError("courses", msg);
        } else if (pending) {
          const matched = matchesPending(pending);
          state.pending = null;
          const result = matched
            ? pending.doneVerb + " học phần " + pending.code + "."
            : "Chưa ghi nhận " + pending.verb + " học phần " + pending.code + ".";
          const gradesError = loadErrors.get("grades");
          if (gradesError) {
            showBanner("warning", result + " " + gradesError, true);
          } else {
            showBanner(matched ? "success" : "warning", result, false);
          }
          return;
        }

        if (loadErrors.size) {
          showBanner("error", [...new Set(loadErrors.values())].join(" "), true);
        }
      } finally {
        state.busy = false;
        retryBtn.disabled = false;
        setCourseButtonsDisabled(Boolean(state.pending));
      }
    }

    document.getElementById("tab-grades").addEventListener("click", () => setTab("grades"));
    document.getElementById("tab-courses").addEventListener("click", () => setTab("courses"));
    document.getElementById("semester-filter").addEventListener("change", renderGrades);
    retryBtn.addEventListener("click", loadAll);
    menuBtn.addEventListener("click", () => setDrawerOpen(!sidebar.classList.contains("open")));
    sidebarClose.addEventListener("click", () => setDrawerOpen(false));
    sidebarBackdrop.addEventListener("click", () => setDrawerOpen(false));
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && sidebar.classList.contains("open")) {
        setDrawerOpen(false);
      }
    });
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


def _forward(port: int, peer: str, method: str, route: str, payload: dict, trace: RequestTrace, *, portal=False):
    client_id = secrets.token_hex(8)
    headers = {
        "traceparent": f"00-{trace.trace_id}-{client_id}-{trace.flags}",
        "Content-Type": "application/json",
    }
    if trace.source == "synthetic":
        headers["X-SentinelOps-Demo"] = "1"
    if portal:
        headers["X-Student-Portal"] = "1"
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
    *, portal_key: str | None = None,
) -> type[BaseHTTPRequestHandler]:
    service = emitter.service_name

    # The shared web account has its own durable enrollment, independent
    # of the private port-forward data set. Only course-service opens SQLite.
    portal_store = None
    if service == "course-service" and store.database and os.environ.get("SITE_COURSES") == "1":
        portal_store = StudentStore(store.database + ".portal")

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
                status, result = _forward(ports[peer], peer, self.command, path, payload, trace, portal=portal_key is not None)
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

            courses = store
            if self.headers.get("X-Student-Portal") == "1":
                if portal_store is None:
                    return 503, {"error": "portal_unavailable"}
                courses = portal_store
            start = now_ns()
            try:
                if self.command == "POST":
                    body = courses.update_enrollment(str(payload.get("code", "")), str(payload.get("action", "enroll")))
                else:
                    body = courses.get_courses()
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
            if portal_key is not None:
                supplied = self.headers.get("Authorization", "").encode("latin-1")
                if not secrets.compare_digest(supplied, ("Bearer " + portal_key).encode()):
                    return self._send_json(403, {"error": "forbidden"})
                if (self.command, route) not in _ROUTES[SERVICE_NAME]:
                    return self._send_json(404, {"error": "not_found"})
            if (self.command, route) in _ROUTES[service]:
                with emitter.request():
                    start = now_ns()
                    # Only the authenticated portal listener identifies browser requests.
                    # Internal labels are accepted solely from the loopback-only listeners.
                    source = "unknown"
                    if portal_key is not None:
                        source = "portal"
                    elif self.server.server_address[0] == "127.0.0.1":
                        if service in {"course-service", "grade-service"} and self.headers.get("X-Student-Portal") == "1":
                            source = "portal"
                        elif self.headers.get("X-SentinelOps-Demo") == "1":
                            source = "synthetic"
                    trace = RequestTrace(self.headers.get("traceparent", ""), source=source)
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
    server, emitter, faults = create_server(**vars(args))
    key = os.environ.get("SITE_STUDENT_KEY")
    if key:
        if args.service != SERVICE_NAME or not args.course_port or not args.grade_port or len(key) < 32:
            raise ValueError("Portal requires a dedicated key and both academic services")
        ports = {"course-service": args.course_port, "grade-service": args.grade_port}
        handler = make_handler(StudentStore(), emitter, faults, ports, portal_key=key)
        gateway = ThreadingHTTPServer(("0.0.0.0", 8105), handler)
        threading.Thread(target=gateway.serve_forever, daemon=True).start()
    print(f"{args.service} listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
