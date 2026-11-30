"""
utils/launcher.py — EXE 배포용 tkinter 런처
  - 최초 실행 시 API 설정 다이얼로그 자동 표시
  - 실운영 / 데모 패널을 나란히 배치 — 각각 완전히 독립된 엔진·설정·DB·로그·UI 포트
    (실운영 :8501, 데모 :8502) 로 동시에 실행 가능
  - 엔진 로그를 별도 콘솔 없이 패널 안에 표시
"""
import os
import sys
import threading
import time
import webbrowser
import subprocess
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext
from pathlib import Path

BG = "#1e1e1e"
FG = "#ffffff"
FG_SUB = "#aaaaaa"
FG_OK = "#00cc88"
FG_WARN = "#ffaa00"
FG_ERR = "#ff4444"
ENTRY_BG = "#2a2a2a"
ENTRY_FG = "#ffffff"
FONT = ("Malgun Gothic", 10)
FONT_BOLD = ("Malgun Gothic", 11, "bold")
FONT_TITLE = ("Malgun Gothic", 16, "bold")


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def _mix(c1: str, c2: str, t: float) -> str:
    """c1→c2 로 t(0~1) 보간"""
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    return _rgb_to_hex(
        int(r1 + (r2 - r1) * t),
        int(g1 + (g2 - g1) * t),
        int(b1 + (b2 - b1) * t),
    )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 라운드 버튼 (Canvas)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class RoundedButton(tk.Canvas):
    """모서리 둥근 커스텀 버튼 — hover / press / disabled 지원"""

    def __init__(
        self,
        parent,
        text: str = "",
        command=None,
        width: int = 120,
        height: int = 42,
        radius: int = 12,
        bg_color: str = "#333333",
        fg_color: str = "#ffffff",
        hover_color: str | None = None,
        press_color: str | None = None,
        disabled_bg: str = "#2a2a2a",
        disabled_fg: str = "#666666",
        font=FONT_BOLD,
        state: str = "normal",
        **kwargs,
    ):
        parent_bg = kwargs.pop("parent_bg", None) or parent.cget("bg")
        super().__init__(
            parent,
            width=width,
            height=height,
            bg=parent_bg,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            **kwargs,
        )
        self._text = text
        self._command = command
        # 주의: self._w 는 tkinter 위젯 경로이므로 덮어쓰면 안 됨
        self._bw = width
        self._bh = height
        self._radius = radius
        self._bg = bg_color
        self._fg = fg_color
        self._hover = hover_color or _mix(bg_color, "#ffffff", 0.18)
        self._press = press_color or _mix(bg_color, "#000000", 0.18)
        self._disabled_bg = disabled_bg
        self._disabled_fg = disabled_fg
        self._font = font
        self._state = state
        self._fill = bg_color

        self._draw(self._bg if state == "normal" else self._disabled_bg,
                   self._fg if state == "normal" else self._disabled_fg)
        if state != "normal":
            self.configure(cursor="arrow")

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _round_rect(self, x1, y1, x2, y2, r, **kw):
        points = [
            x1 + r, y1,
            x2 - r, y1,
            x2, y1,
            x2, y1 + r,
            x2, y2 - r,
            x2, y2,
            x2 - r, y2,
            x1 + r, y2,
            x1, y2,
            x1, y2 - r,
            x1, y1 + r,
            x1, y1,
        ]
        return self.create_polygon(points, smooth=True, **kw)

    def _draw(self, fill: str, fg: str) -> None:
        self.delete("all")
        self._fill = fill
        pad = 1
        self._round_rect(
            pad, pad, self._bw - pad, self._bh - pad,
            self._radius,
            fill=fill, outline="",
        )
        self.create_text(
            self._bw / 2, self._bh / 2,
            text=self._text, fill=fg, font=self._font,
        )

    def _on_enter(self, _e=None):
        if self._state != "normal":
            return
        self._draw(self._hover, self._fg)

    def _on_leave(self, _e=None):
        if self._state != "normal":
            return
        self._draw(self._bg, self._fg)

    def _on_press(self, _e=None):
        if self._state != "normal":
            return
        self._draw(self._press, self._fg)

    def _on_release(self, _e=None):
        if self._state != "normal":
            return
        self._draw(self._hover, self._fg)
        if self._command:
            self._command()

    def config(self, **kwargs):
        """tk.Button 호환 — state / text / command"""
        if "state" in kwargs:
            st = kwargs.pop("state")
            self._state = "disabled" if str(st) in ("disabled", "0") else "normal"
            if self._state == "normal":
                self.configure(cursor="hand2")
                self._draw(self._bg, self._fg)
            else:
                self.configure(cursor="arrow")
                self._draw(self._disabled_bg, self._disabled_fg)
        if "text" in kwargs:
            self._text = kwargs.pop("text")
            fg = self._fg if self._state == "normal" else self._disabled_fg
            fill = self._bg if self._state == "normal" else self._disabled_bg
            self._draw(fill, fg)
        if "command" in kwargs:
            self._command = kwargs.pop("command")
        if kwargs:
            super().configure(**kwargs)

    configure = config


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# API 설정 다이얼로그
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ApiSetupDialog(tk.Toplevel):
    """
    API 설정 모달 다이얼로그.
    - 최초 설정: API 입력 폼에서 공통 비밀번호를 한 번만 받는다
    - 기존 설정 변경: 현재 비밀번호 검증 → 같은 입력 폼
    프로필을 바꾸면 API 값만 바뀌고, 비밀번호는 실운영·데모 공통으로 유지된다.
    성공 시 self.saved = True, self.saved_password 에 사용한 비밀번호
    """

    def __init__(self, parent: tk.Tk, title: str = "Bitget API 초기 설정"):
        super().__init__(parent)
        self.title(title)
        self.resizable(True, True)
        self.minsize(460, 420)
        self.configure(bg=BG)
        self.grab_set()
        self.focus_force()
        self.bind("<Destroy>", self._on_self_destroy, add="+")

        self.saved = False
        self.saved_password: str | None = None
        self._entries: dict[str, tk.Entry] = {}
        self._demo_var = tk.BooleanVar(value=self._load_demo())
        # 저장 대상 프로필: False=live, True=demo
        self._profile_demo_var = tk.BooleanVar(value=self._load_demo())
        self._msg_var = tk.StringVar(value="")
        self._existing_for_edit: dict | None = None
        # 저장 전 실운영/데모 입력값. 라디오를 바꿔도 서로 덮어쓰지 않는다.
        self._profile_drafts: dict[str, dict[str, str]] = {
            "live": {"api_key": "", "secret": "", "passphrase": ""},
            "demo": {"api_key": "", "secret": "", "passphrase": ""},
        }
        self._active_profile: str | None = None

        from utils.crypto import api_config_exists
        self._is_edit = api_config_exists()

        if self._is_edit:
            self._build_verify_ui()
        else:
            self._build_input_ui(existing=None)

        self._place_on_screen()

    # ── 헬퍼 ─────────────────────────────────────────────────────────────────
    def _place_on_screen(self) -> None:
        """
        부모 창 기준으로 중앙 배치하되, 화면 밖으로 나가지 않도록 클램프.
        특히 상단 타이틀바(닫기/이동)가 항상 보이도록 y >= margin 보장.
        """
        self.update_idletasks()
        margin = 24
        win_w = self.winfo_width()
        win_h = self.winfo_height()
        # 아직 크기가 안 잡힌 경우 reqwidth/reqheight 사용
        if win_w <= 1:
            win_w = self.winfo_reqwidth()
        if win_h <= 1:
            win_h = self.winfo_reqheight()

        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()

        parent = self.master
        try:
            px = parent.winfo_rootx()
            py = parent.winfo_rooty()
            pw = parent.winfo_width()
            ph = parent.winfo_height()
            x = px + (pw - win_w) // 2
            y = py + (ph - win_h) // 2
        except Exception:
            x = (screen_w - win_w) // 2
            y = (screen_h - win_h) // 2

        # 화면 경계 안으로 클램프 (타이틀바가 위로 잘리지 않게)
        max_x = max(margin, screen_w - win_w - margin)
        max_y = max(margin, screen_h - win_h - margin)
        x = min(max(margin, x), max_x)
        y = min(max(margin, y), max_y)

        # 창이 화면보다 커도 최소한 상단·좌단은 보이게
        if win_h + margin * 2 > screen_h:
            y = margin
        if win_w + margin * 2 > screen_w:
            x = margin

        self.geometry(f"+{x}+{y}")

    @staticmethod
    def _load_demo() -> bool:
        """저장 대상 슬롯 기본값 — 실운영 (모드는 인스턴스별로 고정되어 settings에 의존하지 않음)"""
        return False

    def _lbl(self, parent, text, fg=FG, font=FONT, **kw):
        return tk.Label(parent, text=text, fg=fg, bg=BG, font=font, **kw)

    def _entry(self, parent, show=""):
        return tk.Entry(parent, bg=ENTRY_BG, fg=ENTRY_FG, insertbackground=FG,
                        relief="flat", font=FONT, show=show, bd=4)

    def _clear_window(self):
        """현재 창 내용 모두 삭제 (단계 전환용)"""
        keep_demo = False
        profile_var = getattr(self, "_profile_demo_var", None)
        if profile_var is not None:
            try:
                keep_demo = bool(profile_var.get())
            except Exception:
                keep_demo = False
        unbind = getattr(self, "_wheel_unbind", None)
        if unbind:
            unbind()
            self._wheel_unbind = None
        for w in self.winfo_children():
            w.destroy()
        self._msg_var = tk.StringVar(value="")
        self._msg_lbl = None
        self._entries = {}
        self._active_profile = None
        # 검증 단계에서 고른 실운영/데모 슬롯은 유지
        self._demo_var = tk.BooleanVar(value=keep_demo)
        self._profile_demo_var = tk.BooleanVar(value=keep_demo)

    def _on_self_destroy(self, event) -> None:
        if event.widget is not self:
            return
        unbind = getattr(self, "_wheel_unbind", None)
        if unbind:
            unbind()
            self._wheel_unbind = None

    def _set_msg(self, text: str) -> None:
        self._msg_var.set(text)
        lbl = getattr(self, "_msg_lbl", None)
        if lbl is None:
            return
        if text.startswith("✅"):
            lbl.config(fg=FG_OK)
        elif text.startswith("ℹ️"):
            lbl.config(fg=FG_SUB)
        else:
            lbl.config(fg=FG_ERR)

    def _make_scroll_body(self) -> tuple[tk.Canvas, tk.Frame]:
        """
        가운데 영역. 내용이 화면보다 길면 이 부분만 스크롤되고
        아래 버튼 줄은 그대로 남는다.
        """
        wrap = tk.Frame(self, bg=BG)
        wrap.pack(side="top", fill="both", expand=True)
        canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        vsb = tk.Scrollbar(
            wrap, orient="vertical", command=canvas.yview,
            bg="#2a2a2a", troughcolor=BG, activebackground="#3a3a3a",
            highlightthickness=0, bd=0,
        )
        inner = tk.Frame(canvas, bg=BG)
        window_id = canvas.create_window((0, 0), window=inner, anchor="nw")

        def _toggle() -> None:
            bbox = canvas.bbox("all")
            need = bool(bbox and (bbox[3] - bbox[1]) > canvas.winfo_height() + 2)
            if need and not vsb.winfo_ismapped():
                vsb.pack(side="right", fill="y")
            elif not need and vsb.winfo_ismapped():
                vsb.pack_forget()

        def _on_inner(_e=None) -> None:
            canvas.configure(scrollregion=canvas.bbox("all") or (0, 0, 0, 0))
            _toggle()

        def _on_canvas(e) -> None:
            canvas.itemconfigure(window_id, width=e.width)
            _toggle()

        def _on_yscroll(first: str, last: str) -> None:
            vsb.set(first, last)
            _toggle()

        canvas.configure(yscrollcommand=_on_yscroll)
        inner.bind("<Configure>", _on_inner)
        canvas.bind("<Configure>", _on_canvas)
        canvas.pack(side="left", fill="both", expand=True)

        def _wheel(e) -> None:
            bbox = canvas.bbox("all")
            if not bbox or (bbox[3] - bbox[1]) <= canvas.winfo_height() + 1:
                return
            canvas.yview_scroll(int(-e.delta / 120), "units")

        def _bind_wheel(_e=None) -> None:
            canvas.bind_all("<MouseWheel>", _wheel)

        def _unbind_wheel(_e=None) -> None:
            try:
                canvas.unbind_all("<MouseWheel>")
            except Exception:
                pass

        canvas.bind("<Enter>", _bind_wheel)
        canvas.bind("<Leave>", _unbind_wheel)
        self._wheel_unbind = _unbind_wheel
        return canvas, inner

    def _fit_scroll_window(self, canvas: tk.Canvas, inner: tk.Frame, width: int = 520) -> None:
        """스크롤 영역은 내용만큼, 창 전체는 화면 안에 들어오게 맞춘다."""
        self.update_idletasks()
        content_h = max(inner.winfo_reqheight(), 1)
        canvas.configure(height=content_h)
        self.update_idletasks()

        margin = 36
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        max_w = min(width, max(460, screen_w - margin * 2))
        max_h = max(420, screen_h - margin * 2)
        req_h = self.winfo_reqheight() + 4
        if req_h > max_h:
            canvas.configure(height=max(120, content_h - (req_h - max_h)))
            req_h = max_h
        self.minsize(min(460, max_w), min(400, req_h))
        self.geometry(f"{max_w}x{req_h}")

    # ── 1단계: 기존 비밀번호 검증 UI ─────────────────────────────────────────
    def _build_verify_ui(self):
        self.geometry("420x380")
        self._lbl(self, "🔑 API 설정 변경", fg=FG_OK, font=FONT_TITLE).pack(pady=(24, 4))
        self._lbl(
            self,
            "기존 암호화 비밀번호를 입력하면\n저장된 API 정보를 확인·변경할 수 있습니다.",
            fg=FG_SUB, font=("Malgun Gothic", 9),
        ).pack(pady=(0, 16))

        frame = tk.Frame(self, bg=BG, padx=32)
        frame.pack(fill="x")

        self._lbl(frame, "현재 암호화 비밀번호", font=("Malgun Gothic", 10, "bold")).pack(anchor="w")
        pw_entry = self._entry(frame, show="●")
        pw_entry.pack(fill="x", ipady=6, pady=(2, 0))
        pw_entry.focus_set()
        self._entries["cur_pw"] = pw_entry
        pw_entry.bind("<Return>", lambda _: self._on_verify())

        # 메시지
        tk.Label(self, textvariable=self._msg_var,
                 fg=FG_ERR, bg=BG, font=("Malgun Gothic", 9)).pack(pady=(10, 0))

        # 버튼
        btn_frame = tk.Frame(self, bg=BG)
        btn_frame.pack(pady=(12, 4))
        RoundedButton(
            btn_frame, text="🔓  확인",
            command=self._on_verify,
            width=130, height=42, radius=12,
            bg_color=FG_OK, fg_color="#062018",
            parent_bg=BG,
        ).pack(side="left", padx=6)
        RoundedButton(
            btn_frame, text="취소",
            command=self.destroy,
            width=90, height=42, radius=12,
            bg_color="#3a3a3a", fg_color=FG,
            font=FONT, parent_bg=BG,
        ).pack(side="left", padx=6)

        # 비밀번호 분실 → 초기화 (텍스트 링크 스타일)
        reset_lbl = tk.Label(
            self, text="비밀번호를 잊으셨나요? 설정 초기화",
            bg=BG, fg="#888888", font=("Malgun Gothic", 9, "underline"),
            cursor="hand2",
        )
        reset_lbl.pack(pady=(8, 12))
        reset_lbl.bind("<Button-1>", lambda _e: self._on_reset())
        reset_lbl.bind("<Enter>", lambda _e: reset_lbl.config(fg=FG_WARN))
        reset_lbl.bind("<Leave>", lambda _e: reset_lbl.config(fg="#888888"))

    def _on_verify(self):
        from utils.crypto import verify_password, load_api_config, list_profiles
        pw = self._entries["cur_pw"].get().strip()
        if not pw:
            self._msg_var.set("❌ 비밀번호를 입력하세요.")
            return
        if not verify_password(pw):
            self._msg_var.set("❌ 비밀번호가 틀렸습니다.")
            return

        # 먼저 보여줄 슬롯: 실운영 키가 있으면 실운영, 없으면 데모
        profiles = list_profiles(pw)
        env = "live" if profiles.get("live") or not profiles.get("demo") else "demo"
        existing = {"password": pw, "_profiles": profiles}
        try:
            existing.update(load_api_config(pw, profile=env))
            existing["_profile"] = env
        except FileNotFoundError:
            # 해당 프로필 없으면 빈 값, 프로필만 표시
            existing["_profile"] = env
        self._verified_old_pw = pw
        self._demo_var.set(env == "demo")
        self._profile_demo_var.set(env == "demo")
        self._clear_window()
        self._build_input_ui(existing=existing)
        self._recenter()

    def _on_reset(self):
        """비밀번호 분실 → 암호화 파일 삭제 후 재등록 화면으로 전환"""
        ok = messagebox.askyesno(
            "API 설정 초기화",
            "암호화된 API 설정을 삭제합니다.\n\n"
            "• 기존 API 키는 복구할 수 없습니다\n"
            "• Bitget API Key를 다시 입력해야 합니다\n\n"
            "계속하시겠습니까?",
            icon="warning",
            parent=self,
        )
        if not ok:
            return

        from utils.crypto import reset_api_config
        reset_api_config()
        self._is_edit = False
        self.saved = False
        messagebox.showinfo(
            "초기화 완료",
            "API 설정이 삭제됐습니다.\n새 API 정보를 입력해주세요.",
            parent=self,
        )
        self._profile_drafts = {
            "live": {"api_key": "", "secret": "", "passphrase": ""},
            "demo": {"api_key": "", "secret": "", "passphrase": ""},
        }
        self._verified_old_pw = ""
        self._clear_window()
        self._build_input_ui(existing=None)
        self._recenter()

    def _recenter(self):
        self._place_on_screen()

    # ── 2단계(또는 최초): 새 정보 입력 UI ────────────────────────────────────
    def _build_input_ui(self, existing: dict | None = None):
        """
        existing: 비밀번호 검증 후 로드된 기존 값
          {"key", "secret", "passphrase", "password"}
        None이면 최초 등록 모드.

        수정 화면과 같은 구성이다. API 키 입력은 위쪽, 저장/취소 버튼은
        항상 창 하단에 고정한다. 최초 등록의 암호화 비밀번호도 버튼 바로
        위에 두어 화면 밖으로 밀리지 않게 한다.
        """
        is_edit = existing is not None
        fresh = bool((existing or {}).get("_fresh"))
        self._edit_existing = existing if is_edit else None

        shared_pw = (
            (existing or {}).get("password", "")
            or getattr(self, "_verified_old_pw", "")
            or ""
        )
        reuse_pw = bool(shared_pw)

        header = tk.Frame(self, bg=BG)
        header.pack(side="top", fill="x")
        footer = tk.Frame(self, bg=BG)
        footer.pack(side="bottom", fill="x")

        self._lbl(header, "🔑 Bitget API 설정", fg=FG_OK, font=FONT_TITLE).pack(pady=(16, 4))
        self._lbl(
            header,
            "실운영·데모 API를 각각 저장할 수 있습니다. 아래 프로필을 확인하세요.",
            fg=FG_OK, font=("Malgun Gothic", 9),
        ).pack(pady=(0, 2))
        profs = (existing or {}).get("_profiles") or {}
        self._lbl(
            header,
            f"등록 상태 — 실운영: {'✅' if profs.get('live') else '❌'}  "
            f"데모: {'✅' if profs.get('demo') else '❌'}",
            fg=FG_SUB, font=("Malgun Gothic", 9),
        ).pack(pady=(0, 6))

        canvas, inner = self._make_scroll_body()
        frame = tk.Frame(inner, bg=BG, padx=28)
        frame.pack(fill="x")

        self._lbl(frame, "저장할 API 프로필", font=("Malgun Gothic", 10, "bold")).pack(anchor="w", pady=(4, 2))
        pf = tk.Frame(frame, bg=BG)
        pf.pack(fill="x", pady=(0, 6))
        tk.Radiobutton(
            pf, text="🔴 실운영 API", variable=self._profile_demo_var, value=False,
            command=self._on_profile_switch,
            fg=FG_ERR, bg=BG, selectcolor=BG, activebackground=BG,
            font=("Malgun Gothic", 10, "bold"),
        ).pack(side="left", padx=(0, 16))
        tk.Radiobutton(
            pf, text="🟡 데모 API", variable=self._profile_demo_var, value=True,
            command=self._on_profile_switch,
            fg=FG_WARN, bg=BG, selectcolor=BG, activebackground=BG,
            font=("Malgun Gothic", 10, "bold"),
        ).pack(side="left")

        self._lbl(
            frame,
            "※ 암호화 비밀번호는 실운영·데모 공통 1개입니다.",
            fg=FG_OK, font=("Malgun Gothic", 9),
        ).pack(anchor="w", pady=(2, 4))

        fields = [
            ("API Key", "api_key", existing.get("key", "") if is_edit else ""),
            ("Secret Key", "secret", existing.get("secret", "") if is_edit else ""),
            ("Passphrase", "passphrase", existing.get("passphrase", "") if is_edit else ""),
        ]
        for label, key, default in fields:
            self._lbl(frame, label, font=("Malgun Gothic", 10, "bold")).pack(anchor="w", pady=(8, 2))
            e = self._entry(frame)
            e.pack(fill="x", ipady=6)
            if default:
                e.insert(0, default)
            self._entries[key] = e

        if is_edit and not fresh:
            self._lbl(
                frame,
                "※ 기존 값이 표시됩니다. 필요한 항목만 수정 후 저장하세요.",
                fg=FG_SUB, font=("Malgun Gothic", 8),
            ).pack(anchor="w", pady=(8, 0))
        self._lbl(
            frame,
            "※ 둘 다 등록 시 기본은 실운영(데모 선택 가능). 하나만 있으면 해당 모드만 사용.",
            fg=FG_SUB, font=("Malgun Gothic", 8),
        ).pack(anchor="w", pady=(6, 8))

        foot = tk.Frame(footer, bg=BG, padx=28)
        foot.pack(fill="x")
        if reuse_pw:
            for key, val in (("enc_pw", shared_pw), ("enc_pw2", shared_pw)):
                e = self._entry(foot, show="●")
                e.insert(0, val)
                self._entries[key] = e
            self._lbl(
                foot,
                "※ 암호화 비밀번호는 실운영·데모 공통으로 이미 입력됐습니다.",
                fg=FG_SUB, font=("Malgun Gothic", 8),
            ).pack(anchor="w", pady=(8, 0))
            self._entries["passphrase"].bind("<Return>", lambda _: self._on_save())
        else:
            rule = tk.Frame(foot, bg="#6a6a6a", height=1)
            rule.pack(fill="x", pady=(12, 8))
            rule.pack_propagate(False)
            self._lbl(
                foot, "암호화 비밀번호 (실운영·데모 공통)",
                font=("Malgun Gothic", 10, "bold"),
            ).pack(anchor="w", pady=(8, 2))
            pw_entry = self._entry(foot, show="●")
            pw_entry.pack(fill="x", ipady=6)
            self._entries["enc_pw"] = pw_entry
            self._lbl(
                foot, "암호화 비밀번호 확인",
                font=("Malgun Gothic", 10, "bold"),
            ).pack(anchor="w", pady=(8, 2))
            pw_confirm = self._entry(foot, show="●")
            pw_confirm.pack(fill="x", ipady=6)
            self._entries["enc_pw2"] = pw_confirm
            pw_confirm.bind("<Return>", lambda _: self._on_save())
            self._lbl(
                foot,
                "※ 실운영·데모를 바꿔도 이 비밀번호는 그대로입니다. 두 입력이 같아야 저장됩니다.",
                fg=FG_SUB, font=("Malgun Gothic", 8),
            ).pack(anchor="w", pady=(6, 0))

        self._msg_lbl = tk.Label(
            footer, textvariable=self._msg_var,
            fg=FG_ERR, bg=BG, font=("Malgun Gothic", 9),
            wraplength=440, justify="center",
        )
        self._msg_lbl.pack(pady=(6, 0))

        btn_frame = tk.Frame(footer, bg=BG)
        btn_frame.pack(pady=(6, 14))
        RoundedButton(
            btn_frame, text="✅  저장 및 완료",
            command=self._on_save,
            width=150, height=44, radius=12,
            bg_color=FG_OK, fg_color="#062018",
            parent_bg=BG,
        ).pack(side="left", padx=6)
        RoundedButton(
            btn_frame, text="취소",
            command=self.destroy,
            width=90, height=44, radius=12,
            bg_color="#3a3a3a", fg_color=FG,
            font=FONT, parent_bg=BG,
        ).pack(side="left", padx=6)

        self._active_profile = "demo" if self._profile_demo_var.get() else "live"
        self._on_profile_switch()
        self._entries["api_key"].focus_set()
        self._fit_scroll_window(canvas, inner)

    def _api_field_values(self) -> dict[str, str]:
        return {
            field: (self._entries[field].get() if field in self._entries else "")
            for field in ("api_key", "secret", "passphrase")
        }

    def _fill_api_fields(self, values: dict[str, str]) -> None:
        for field in ("api_key", "secret", "passphrase"):
            entry = self._entries.get(field)
            if entry is None:
                continue
            entry.delete(0, "end")
            text = values.get(field, "")
            if text:
                entry.insert(0, text)

    def _stash_profile_draft(self, profile: str) -> None:
        drafts = getattr(self, "_profile_drafts", None)
        if drafts is None or profile not in drafts:
            return
        drafts[profile] = self._api_field_values()

    def _on_profile_switch(self) -> None:
        """실운영/데모 전환 시 해당 슬롯 값만 표시. 수정 화면과 같다."""
        if "api_key" not in self._entries:
            return

        new_profile = "demo" if self._profile_demo_var.get() else "live"
        old = getattr(self, "_active_profile", None)
        if old and old != new_profile:
            self._stash_profile_draft(old)
        self._active_profile = new_profile
        label = "데모" if new_profile == "demo" else "실운영"

        pw = (
            getattr(self, "_verified_old_pw", "")
            or (self._edit_existing or {}).get("password", "")
            or ""
        )
        from utils.crypto import api_config_exists, load_api_config
        if pw and api_config_exists():
            try:
                creds = load_api_config(pw, profile=new_profile)
                values = {
                    "api_key": creds.get("key", ""),
                    "secret": creds.get("secret", ""),
                    "passphrase": creds.get("passphrase", ""),
                }
                self._fill_api_fields(values)
                self._profile_drafts[new_profile] = values
                self._set_msg(f"✅ {label} 슬롯 저장값을 불러왔습니다.")
                return
            except FileNotFoundError:
                pass
            except Exception as exc:
                self._set_msg(f"❌ 키 불러오기 실패: {exc}")
                return

        draft = self._profile_drafts.get(new_profile) or {
            "api_key": "", "secret": "", "passphrase": "",
        }
        self._fill_api_fields(draft)
        if any(draft.values()):
            self._set_msg(f"ℹ️ {label}에 입력 중인 값을 표시합니다.")
        else:
            self._set_msg(f"ℹ️ {label} 슬롯은 비어 있습니다. 새로 입력하세요.")

    # ── 저장 ─────────────────────────────────────────────────────────────────
    def _on_save(self):
        vals = {k: e.get().strip() for k, e in self._entries.items()
                if k != "cur_pw"}

        if not vals.get("enc_pw"):
            self._set_msg("❌ 암호화 비밀번호를 입력하세요.")
            return
        if "enc_pw2" in self._entries and self._entries["enc_pw2"].winfo_ismapped():
            if not vals.get("enc_pw2"):
                self._set_msg("❌ 암호화 비밀번호 확인을 입력하세요.")
                return
            if vals["enc_pw"] != vals["enc_pw2"]:
                self._set_msg("❌ 비밀번호가 일치하지 않습니다.")
                return
        if len(vals["enc_pw"]) < 6:
            self._set_msg("❌ 비밀번호는 6자 이상이어야 합니다.")
            return

        # 화면에 보이는 슬롯을 초안에 반영한 뒤, 입력이 끝난 슬롯을 모두 저장한다.
        current = self._active_profile or (
            "demo" if self._profile_demo_var.get() else "live"
        )
        self._stash_profile_draft(current)
        labels = {"live": "실운영", "demo": "데모"}
        ready: list[tuple[str, dict[str, str]]] = []
        partial: list[str] = []
        for profile in ("live", "demo"):
            raw = self._profile_drafts.get(profile) or {}
            slot = {k: (raw.get(k) or "").strip() for k in ("api_key", "secret", "passphrase")}
            filled = [k for k, v in slot.items() if v]
            if len(filled) == 3:
                ready.append((profile, slot))
            elif filled:
                partial.append(labels[profile])
        if partial:
            self._set_msg(f"❌ {', '.join(partial)} 입력이 끝나지 않았습니다. 세 항목을 모두 입력하세요.")
            return
        if not ready:
            self._set_msg("❌ 실운영 또는 데모 API를 입력하세요.")
            return

        try:
            from utils.crypto import save_api_config, api_config_exists, verify_password

            if api_config_exists() and not verify_password(vals["enc_pw"]):
                self._set_msg("❌ 기존 파일과 암호화 비밀번호가 다릅니다.")
                return

            for profile, slot in ready:
                save_api_config(
                    slot["api_key"], slot["secret"], slot["passphrase"],
                    vals["enc_pw"], profile=profile,
                )

            self.saved = True
            self.saved_password = vals["enc_pw"]
            saved_labels = ", ".join(labels[p] for p, _ in ready)
            messagebox.showinfo(
                "저장 완료",
                f"✅ {saved_labels} API가 저장됐습니다.\n"
                "해당 인스턴스를 (재)시작하면 적용됩니다.\n\n"
                "암호화 비밀번호는 실운영·데모 공통입니다.\n"
                "반드시 기억해두세요.",
            )
            self.destroy()

        except Exception as exc:
            self._set_msg(f"❌ 저장 실패: {exc}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 암호화 비밀번호 입력 (엔진 시작 시)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class PasswordDialog(tk.Toplevel):
    def __init__(self, parent: tk.Tk):
        super().__init__(parent)
        self.title("암호화 비밀번호")
        self.resizable(False, False)
        self.configure(bg=BG)
        self.grab_set()
        self.focus_force()
        self.password: str | None = None

        tk.Label(
            self, text="API 복호화 비밀번호를 입력하세요",
            fg=FG, bg=BG, font=FONT,
        ).pack(padx=24, pady=(20, 8))

        self._entry = tk.Entry(
            self, bg=ENTRY_BG, fg=ENTRY_FG, insertbackground=FG,
            relief="flat", font=FONT, show="●", bd=4, width=28,
        )
        self._entry.pack(padx=24, ipady=6)
        self._entry.focus_set()
        self._entry.bind("<Return>", lambda _: self._ok())

        self._msg = tk.StringVar(value="")
        tk.Label(self, textvariable=self._msg, fg=FG_ERR, bg=BG,
                 font=("Malgun Gothic", 9)).pack(pady=4)

        bf = tk.Frame(self, bg=BG)
        bf.pack(pady=(4, 16))
        RoundedButton(
            bf, text="확인",
            command=self._ok,
            width=100, height=36, radius=10,
            bg_color=FG_OK, fg_color="#062018",
            parent_bg=BG,
        ).pack(side="left", padx=6)
        RoundedButton(
            bf, text="취소",
            command=self.destroy,
            width=80, height=36, radius=10,
            bg_color="#3a3a3a", fg_color=FG,
            font=FONT, parent_bg=BG,
        ).pack(side="left", padx=6)

        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_reqwidth()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_reqheight()) // 2
        self.geometry(f"+{max(24, x)}+{max(24, y)}")

    def _ok(self):
        from utils.crypto import verify_password
        pw = self._entry.get().strip()
        if not pw:
            self._msg.set("비밀번호를 입력하세요.")
            return
        if not verify_password(pw):
            self._msg.set("비밀번호가 틀렸습니다.")
            return
        self.password = pw
        self.destroy()



# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 프로세스 유틸
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _port_open(port: int, timeout: float = 0.4) -> bool:
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            return sock.connect_ex(("127.0.0.1", port)) == 0
    except OSError:
        return False


def _kill_tree(proc: subprocess.Popen | None) -> None:
    """엔진 + 자식(Streamlit)까지 프로세스 트리 전체 종료"""
    if proc is None or proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, creationflags=_NO_WINDOW,
            )
        else:
            proc.terminate()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _pids_listening_on(port: int) -> list[int]:
    """해당 포트를 LISTEN 중인 PID 목록 (Windows netstat)"""
    pids: set[int] = set()
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True, text=True, errors="replace",
            creationflags=_NO_WINDOW,
        ).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[3].upper() == "LISTENING" \
                    and parts[1].endswith(f":{port}"):
                pids.add(int(parts[4]))
    except Exception:
        pass
    return sorted(pids)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 프로필 패널 — 실운영 / 데모 각각 완전히 독립된 엔진 + Streamlit + 로그
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class ProfilePanel:
    """
    하나의 프로필(live | demo) 전용 제어판.
    자신만의 엔진 프로세스·설정 파일·DB·로그·Streamlit 포트를 가지므로
    다른 패널과 동시에 실행해도 서로 영향이 없다.
    """

    def __init__(self, app: "LauncherWindow", parent: tk.Frame, profile: str):
        from utils import instance as inst
        self.inst = inst
        self.app = app
        self.root = app.root
        self.profile = inst.normalize(profile)
        self.port = inst.ui_port(self.profile)
        self.is_live = self.profile == inst.PROFILE_LIVE

        self.engine_proc: subprocess.Popen | None = None
        self._running = False
        self._stopping = False

        self.accent = FG_ERR if self.is_live else FG_WARN
        self._build(parent)

    # ── UI ───────────────────────────────────────────────────────────────────
    def _build(self, parent: tk.Frame) -> None:
        inst = self.inst
        box = tk.Frame(parent, bg=BG, highlightthickness=1,
                       highlightbackground=self.accent, highlightcolor=self.accent)
        box.pack(fill="both", expand=True)
        self.box = box

        head = tk.Frame(box, bg=BG)
        head.pack(fill="x", padx=12, pady=(10, 2))
        tk.Label(
            head, text=inst.badge(self.profile),
            font=("Malgun Gothic", 14, "bold"), fg=self.accent, bg=BG,
        ).pack(side="left")
        self.run_var = tk.StringVar(value="● 중지")
        self.run_lbl = tk.Label(
            head, textvariable=self.run_var,
            font=("Malgun Gothic", 10, "bold"), fg=FG_SUB, bg=BG,
        )
        self.run_lbl.pack(side="right")

        self.info_var = tk.StringVar(value="")
        tk.Label(
            box, textvariable=self.info_var, font=("Malgun Gothic", 9),
            fg=FG_SUB, bg=BG, justify="left", anchor="w",
        ).pack(fill="x", padx=12)

        self.status_var = tk.StringVar(value="대기 중")
        tk.Label(
            box, textvariable=self.status_var, font=FONT, fg=FG, bg=BG, anchor="w",
        ).pack(fill="x", padx=12, pady=(2, 0))

        self.pbar = ttk.Progressbar(box, mode="indeterminate", length=120)
        self.pbar.pack(fill="x", padx=12, pady=(4, 6))

        btns = tk.Frame(box, bg=BG)
        btns.pack(fill="x", padx=12, pady=(0, 8))

        self.btn_start = RoundedButton(
            btns, text="▶ 시작", command=self.start,
            width=96, height=40, radius=12,
            bg_color="#c53030" if self.is_live else FG_OK,
            fg_color=FG if self.is_live else "#062018",
            font=("Malgun Gothic", 10, "bold"), parent_bg=BG,
        )
        self.btn_start.pack(side="left", padx=(0, 6))

        self.btn_stop = RoundedButton(
            btns, text="■ 중지", command=self.stop,
            width=90, height=40, radius=12,
            bg_color="#5a2020", fg_color=FG,
            font=("Malgun Gothic", 10, "bold"),
            state="disabled", parent_bg=BG,
        )
        self.btn_stop.pack(side="left", padx=(0, 6))

        RoundedButton(
            btns, text="🌐 UI", command=lambda: self.open_browser(""),
            width=76, height=40, radius=12,
            bg_color="#2b6cb0", fg_color=FG,
            font=("Malgun Gothic", 10, "bold"), parent_bg=BG,
        ).pack(side="left", padx=(0, 6))

        RoundedButton(
            btns, text="⚙ 설정", command=lambda: self.open_browser("settings"),
            width=80, height=40, radius=12,
            bg_color="#3a3a3a", fg_color=FG,
            font=("Malgun Gothic", 10, "bold"), parent_bg=BG,
        ).pack(side="left")

        lh = tk.Frame(box, bg=BG)
        lh.pack(fill="x", padx=12)
        tk.Label(
            lh, text="엔진 로그", font=("Malgun Gothic", 9, "bold"),
            fg=FG_SUB, bg=BG,
        ).pack(side="left")
        RoundedButton(
            lh, text="지우기", command=self.clear_log,
            width=56, height=24, radius=8,
            bg_color="#2a2a2a", fg_color="#999999",
            font=("Malgun Gothic", 8), parent_bg=BG,
        ).pack(side="right")

        self.log_text = scrolledtext.ScrolledText(
            box, bg="#121212", fg="#d0d0d0", insertbackground=FG,
            font=("Malgun Gothic", 9), relief="flat",
            state="disabled", wrap="word", height=10,
        )
        self.log_text.pack(fill="both", expand=True, padx=12, pady=(4, 10))
        self.log_text.tag_configure("err", foreground=FG_ERR)
        self.log_text.tag_configure("warn", foreground=FG_WARN)
        self.log_text.tag_configure("ok", foreground=FG_OK)

        self._key_available: bool | None = None  # None=미확인, True/False=키 등록 여부
        self.refresh_info()
        self.append_log(
            f"준비 완료. [▶ 시작]으로 {inst.label(self.profile)} 인스턴스를 "
            f"독립 실행합니다 (UI 포트 {self.port}).\n", "ok",
        )

    # ── 정보 / 로그 ──────────────────────────────────────────────────────────
    def refresh_info(self) -> None:
        try:
            cfg = self.inst.load_settings(self.profile)
            sym = cfg.get("trading", {}).get("symbol", "-")
        except Exception:
            sym = "-"
        # 종목 + UI 주소만 표시 (설정 파일·DB 경로는 숨김)
        self.info_var.set(f"종목: {sym}   ·   UI: http://localhost:{self.port}")

    def set_key_available(self, available: bool) -> None:
        """해당 슬롯 API 키 유무에 따라 시작 버튼 활성/비활성"""
        self._key_available = available
        if self._running:
            return
        if available:
            self.btn_start.config(state="normal")
            if "API 미등록" in self.status_var.get():
                self.status_var.set("대기 중")
        else:
            self.btn_start.config(state="disabled")
            self.status_var.set(
                f"{self.inst.label(self.profile)} API 미등록 — [🔑 API 설정]에서 등록"
            )

    def append_log(self, line: str, tag: str | None = None) -> None:
        def _do():
            self.log_text.configure(state="normal")
            if tag:
                self.log_text.insert("end", line, tag)
            elif "ERROR" in line or "Error" in line or "Traceback" in line:
                self.log_text.insert("end", line, "err")
            elif "WARNING" in line or "⚠" in line:
                self.log_text.insert("end", line, "warn")
            else:
                self.log_text.insert("end", line)
            self.log_text.see("end")
            self.log_text.configure(state="disabled")
        self.root.after(0, _do)

    def clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    @property
    def running(self) -> bool:
        return self._running

    # ── 시작 ─────────────────────────────────────────────────────────────────
    def start(self) -> None:
        if self._running:
            return
        inst = self.inst
        mode = inst.label(self.profile)

        from utils.crypto import api_config_exists, profile_exists
        if not api_config_exists():
            messagebox.showwarning(
                "API 설정 필요",
                "API 키가 설정되지 않았습니다.\n먼저 API 설정을 완료해주세요.",
            )
            self.app.open_api_dialog(first_time=True)
            return

        pw = self.app.get_password()
        if not pw:
            return
        # 비밀번호 확인 직후 양쪽 패널 활성/비활성 반영
        self.app.refresh_panel_availability(pw)

        if not profile_exists(pw, self.profile):
            messagebox.showerror(
                f"{mode} API 없음",
                f"{mode} API 키가 등록되어 있지 않습니다.\n\n"
                f"[🔑 API]에서 '{mode} API' 슬롯에 키를 저장한 뒤\n"
                f"다시 [▶ 시작]을 눌러주세요.",
            )
            return

        # 이 프로필 포트를 다른 프로세스(이전 실행의 잔여 Streamlit 등)가 쓰고 있으면 정리
        if _port_open(self.port):
            if not self._free_port():
                return

        if self.is_live and not messagebox.askyesno(
            "실운영 시작 확인",
            "🔴 실운영 인스턴스를 시작합니다.\n\n"
            "실제 자금이 사용됩니다. 계속할까요?",
        ):
            return

        inst.ensure_settings(self.profile)
        self.refresh_info()

        self._running = True
        self._stopping = False
        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")
        self.status_var.set(f"엔진 시작 중... ({mode})")
        self.run_var.set("● 시작 중")
        self.run_lbl.config(fg=FG_WARN)
        self.pbar.start(12)
        self.append_log(
            f"\n──── {inst.badge(self.profile)} 인스턴스 시작 ────\n",
            "warn" if self.is_live else "ok",
        )
        self.app.update_title()
        threading.Thread(target=self._run_engine, daemon=True).start()

    def _free_port(self) -> bool:
        pids = _pids_listening_on(self.port)
        if not pids:
            messagebox.showerror(
                "포트 사용 중",
                f"포트 {self.port} 를 다른 프로그램이 사용 중입니다.\n"
                f"해당 프로그램을 종료한 뒤 다시 시작하세요.",
            )
            return False
        if not messagebox.askyesno(
            "포트 사용 중",
            f"포트 {self.port} 를 사용하는 프로세스가 있습니다 (PID {', '.join(map(str, pids))}).\n"
            f"이전 실행의 잔여 UI일 수 있습니다. 종료하고 계속할까요?",
        ):
            return False
        for pid in pids:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True, creationflags=_NO_WINDOW,
                )
            except Exception:
                pass
        for _ in range(20):
            if not _port_open(self.port):
                return True
            time.sleep(0.2)
        messagebox.showerror("포트 사용 중", f"포트 {self.port} 를 해제하지 못했습니다.")
        return False

    # ── 엔진 프로세스 ────────────────────────────────────────────────────────
    def _run_engine(self) -> None:
        inst = self.inst
        try:
            script = Path(__file__).parent.parent / "main.py"
            env = os.environ.copy()
            if self.app.enc_password:
                env["TRADING_BITGET_PASSWORD"] = self.app.enc_password
            env["TRADING_PROFILE"] = self.profile
            env["TRADING_ROLE"] = "engine"
            # Windows 한글 깨짐 방지 — 자식 프로세스 stdout을 UTF-8로 강제
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"

            self.engine_proc = subprocess.Popen(
                [sys.executable, "-u", str(script), "--profile", self.profile],
                cwd=str(script.parent),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=_NO_WINDOW,
            )

            self.root.after(0, lambda: self.status_var.set("엔진·UI 기동 중..."))

            def _open_when_ready():
                if self._wait_port(self.port, timeout=25):
                    self.root.after(0, self._on_ready)
                else:
                    self.root.after(
                        0,
                        lambda: self.status_var.set(
                            "UI 대기 시간 초과 — [🌐 UI]로 재시도"
                        ),
                    )
            threading.Thread(target=_open_when_ready, daemon=True).start()

            assert self.engine_proc.stdout is not None
            env_mismatch_msg = ""
            for line in self.engine_proc.stdout:
                self.append_log(line)
                low = line.lower()
                if (
                    "30017" in line
                    or "environment does not match" in low
                    or "데모용이 아닙니다" in line
                    or "실운영용이 아닙니다" in line
                ):
                    env_mismatch_msg = line.strip()

            self.engine_proc.wait()
            code = self.engine_proc.returncode
            if self._stopping:
                self.append_log("\n사용자 요청으로 중지됐습니다.\n", "warn")
            elif code and code != 0:
                self.append_log(f"\n엔진 종료 코드: {code}\n", "err")
                if env_mismatch_msg:
                    help_msg = (
                        f"[{inst.label(self.profile)}] API 키와 거래 환경이 일치하지 않습니다 (오류 30017).\n\n"
                        "· 실운영 → Bitget 실계정에서 발급한 API Key\n"
                        "· 데모 → Bitget 데모 화면에서 발급한 Demo API Key\n\n"
                        "[🔑 API]에서 해당 슬롯의 키를 다시 등록한 뒤 재시작하세요."
                    )
                    self.root.after(0, lambda m=help_msg: self._on_engine_error(m))
            else:
                self.append_log("\n엔진이 정상 종료됐습니다.\n", "ok")
        except Exception as exc:
            self.root.after(0, lambda e=exc: self._on_engine_error(str(e)))
        finally:
            self.root.after(0, self._on_engine_stopped)

    @staticmethod
    def _wait_port(port: int, timeout: float = 20.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if _port_open(port):
                return True
            time.sleep(0.4)
        return False

    def _on_ready(self) -> None:
        self.status_var.set(f"실행 중 · http://localhost:{self.port}")
        self.run_var.set("● 실행 중")
        self.run_lbl.config(fg=FG_OK)
        self.open_browser("")

    # ── 브라우저 ─────────────────────────────────────────────────────────────
    def open_browser(self, page: str = "") -> None:
        url = f"http://localhost:{self.port}" + (f"/{page}" if page else "")
        if not self._wait_port(self.port, timeout=2.0):
            messagebox.showwarning(
                "Streamlit 미실행",
                f"{url} 에 연결할 수 없습니다.\n\n"
                f"[▶ 시작]으로 {self.inst.label(self.profile)} 인스턴스를 먼저 실행하세요.",
            )
            self.status_var.set("UI 연결 실패 — 시작 후 재시도")
            return
        self.status_var.set(f"브라우저 열기: {url}")
        webbrowser.open(url)

    # ── 중지 ─────────────────────────────────────────────────────────────────
    def stop(self, confirm: bool = True) -> None:
        if not self._running:
            return
        if confirm and not messagebox.askyesno(
            "중지 확인",
            f"{self.inst.badge(self.profile)} 인스턴스만 중지합니다.\n"
            f"(다른 모드는 계속 실행됩니다)\n\n계속할까요?",
        ):
            return
        self._stopping = True
        self.status_var.set("중지 중...")
        self.append_log("중지 요청...\n", "warn")
        _kill_tree(self.engine_proc)

    def kill_now(self) -> None:
        """런처 종료 시 호출 — 확인 없이 즉시 종료"""
        self._stopping = True
        _kill_tree(self.engine_proc)

    def _on_engine_error(self, msg: str) -> None:
        self.status_var.set(f"오류: {msg[:50]}")
        self.append_log(f"오류: {msg}\n", "err")
        messagebox.showerror(f"{self.inst.label(self.profile)} 엔진 오류", msg)

    def _on_engine_stopped(self) -> None:
        self._running = False
        self._stopping = False
        self.pbar.stop()
        self.btn_stop.config(state="disabled")
        self.status_var.set("중지됨")
        self.run_var.set("● 중지")
        self.run_lbl.config(fg=FG_SUB)
        # 키 유무에 따라 시작 버튼 복구 (없으면 계속 비활성)
        if self._key_available is False:
            self.set_key_available(False)
        else:
            self.btn_start.config(state="normal")
        self.refresh_info()
        self.app.update_title()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 메인 런처 창 — 실운영 / 데모 패널을 나란히 배치 (동시 실행 가능)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class LauncherWindow:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Bitget 매매 봇")
        self.root.minsize(920, 540)
        self.root.resizable(True, True)
        self.root.configure(bg=BG)

        self.enc_password: str | None = None   # 세션 동안 한 번만 입력 (실운영·데모 공통)
        self.panels: dict[str, ProfilePanel] = {}
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.root.update_idletasks()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        ww = min(1180, max(920, sw - 80))
        wh = min(660, max(540, sh - 120))
        mx = max(24, (sw - ww) // 2)
        my = max(24, (sh - wh) // 2)
        self.root.geometry(f"{ww}x{wh}+{mx}+{my}")

        self.root.after(300, self._check_api_on_startup)

    # ── UI 구성 ───────────────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        top = tk.Frame(self.root, bg=BG)
        top.pack(fill="x", padx=16, pady=(14, 6))

        tk.Label(
            top, text="📈 Bitget 매매 봇",
            font=FONT_TITLE, fg=FG_OK, bg=BG,
        ).pack(side="left")
        tk.Label(
            top, text="  실운영 · 데모 독립 실행",
            font=("Malgun Gothic", 10), fg=FG_SUB, bg=BG,
        ).pack(side="left", pady=(6, 0))

        RoundedButton(
            top, text="🔑 API 설정",
            command=self.open_api_dialog,
            width=110, height=36, radius=12,
            bg_color="#3a3a3a", fg_color=FG,
            font=("Malgun Gothic", 10, "bold"), parent_bg=BG,
        ).pack(side="right")

        self.api_status_var = tk.StringVar(value="")
        self.api_status_lbl = tk.Label(
            top, textvariable=self.api_status_var,
            font=("Malgun Gothic", 10, "bold"), bg=BG,
        )
        self.api_status_lbl.pack(side="right", padx=(0, 12))

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        body.columnconfigure(0, weight=1, uniform="col")
        body.columnconfigure(1, weight=1, uniform="col")
        body.rowconfigure(0, weight=1)

        from utils import instance as inst
        for col, profile in enumerate((inst.PROFILE_LIVE, inst.PROFILE_DEMO)):
            holder = tk.Frame(body, bg=BG)
            holder.grid(row=0, column=col, sticky="nsew",
                        padx=(0, 6) if col == 0 else (6, 0))
            self.panels[profile] = ProfilePanel(self, holder, profile)

    def update_title(self) -> None:
        running = [p.inst.label(k) for k, p in self.panels.items() if p.running]
        suffix = f" — 실행 중: {', '.join(running)}" if running else ""
        self.root.title("Bitget 매매 봇" + suffix)

    # ── API 설정 / 비밀번호 ───────────────────────────────────────────────────
    def _refresh_api_status(self) -> None:
        from utils.crypto import api_config_exists
        if api_config_exists():
            self.api_status_var.set("🔒 API 설정: 저장됨")
            self.api_status_lbl.config(fg=FG_OK)
        else:
            self.api_status_var.set("⚠️ API 설정이 없습니다")
            self.api_status_lbl.config(fg=FG_WARN)

    def refresh_panel_availability(self, password: str | None = None) -> None:
        """
        등록된 API 키에 따라 패널 시작 버튼 활성/비활성.
        실운영 키 없으면 실운영 [▶ 시작] 비활성, 데모만 시작 가능.
        """
        from utils.crypto import api_config_exists, list_profiles, verify_password
        pw = password or self.enc_password
        if not api_config_exists() or not pw or not verify_password(pw):
            # 키 파일 없거나 비밀번호 미확인 → 둘 다 비활성(시작 시 비밀번호 입력으로 확인)
            for p in self.panels.values():
                if not p.running:
                    p.btn_start.config(state="normal")  # 클릭 시 비밀번호·키 검사
            return
        profs = list_profiles(pw)
        for key, panel in self.panels.items():
            panel.set_key_available(bool(profs.get(key, False)))

    def _check_api_on_startup(self) -> None:
        from utils.crypto import api_config_exists
        self._refresh_api_status()
        if not api_config_exists():
            self.open_api_dialog(first_time=True)
        elif self.enc_password:
            self.refresh_panel_availability()

    def open_api_dialog(self, first_time: bool = False) -> None:
        title = "Bitget API 초기 설정 (필수)" if first_time else "Bitget API 설정 변경"
        dlg = ApiSetupDialog(self.root, title=title)
        self.root.wait_window(dlg)
        self._refresh_api_status()
        if not dlg.saved:
            return
        # 방금 저장에 쓴 비밀번호를 세션에 둔다. 저장 직후 다시 묻지 않는다.
        if dlg.saved_password:
            self.enc_password = dlg.saved_password
            self.refresh_panel_availability(dlg.saved_password)
        for p in self.panels.values():
            p.refresh_info()

    def get_password(self) -> str | None:
        """암호화 비밀번호 — 세션 내 한 번만 입력 (두 패널 공용)"""
        if self.enc_password:
            return self.enc_password
        dlg = PasswordDialog(self.root)
        self.root.wait_window(dlg)
        if dlg.password:
            self.enc_password = dlg.password
            self.refresh_panel_availability(dlg.password)
        return dlg.password

    # ── 종료 ─────────────────────────────────────────────────────────────────
    def _on_close(self) -> None:
        running = [p for p in self.panels.values() if p.running]
        if running:
            names = ", ".join(p.inst.label(p.profile) for p in running)
            if not messagebox.askyesno(
                "종료 확인",
                f"실행 중인 인스턴스가 있습니다 ({names}).\n모두 중지하고 종료할까요?",
            ):
                return
            for p in running:
                p.kill_now()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main():
    app = LauncherWindow()
    app.run()


if __name__ == "__main__":
    main()
