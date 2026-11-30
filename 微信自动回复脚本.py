import sys
import pyautogui
import pyperclip
import os
import time
import random
import json
import logging
import psutil
import re
import ast
import operator
import winsound  # 用于播放保存成功的音效
from collections import OrderedDict

from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, 
                               QHBoxLayout, QLabel, QPushButton, QTextEdit, 
                               QTabWidget, QListWidget, QLineEdit, QSpinBox, 
                               QDoubleSpinBox, QMessageBox, QGroupBox, QFormLayout,
                               QGridLayout, QStackedWidget, QScrollArea, QFrame,
                               QSizePolicy, QDialog, QTableWidget, QTableWidgetItem, QHeaderView)
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont

from wechatauto import WeChatDB
from wechatauto.db import Listener

BASE_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
BLACKLIST_FILE = os.path.join(BASE_DIR, "blacklist.txt")
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
SCHEDULE_FILE = os.path.join(BASE_DIR, "schedule.json")

_ORPHAN_THREADS = []

# ---------- 安全的 AST 解析器 ----------
ALLOWED_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}

def safe_eval(node):
    if isinstance(node, ast.Expression):
        return safe_eval(node.body)
    elif isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return node.value
        raise ValueError("只支持数字")
    elif isinstance(node, ast.BinOp):
        if type(node.op) in ALLOWED_OPERATORS:
            left = safe_eval(node.left)
            right = safe_eval(node.right)
            return ALLOWED_OPERATORS[type(node.op)](left, right)
        raise ValueError("不支持的运算符")
    elif isinstance(node, ast.UnaryOp):
        if type(node.op) in ALLOWED_OPERATORS:
            operand = safe_eval(node.operand)
            return ALLOWED_OPERATORS[type(node.op)](operand)
        raise ValueError("不支持的一元运算符")
    raise ValueError("不支持的表达式")

class LogSignalHandler(logging.Handler):
    def __init__(self, signal):
        super().__init__()
        self.signal = signal

    def emit(self, record):
        msg = self.format(record)
        self.signal.emit(msg)

# ==========================================
# 通用深色提示弹窗（无系统音效）
# ==========================================
class CustomDialog(QDialog):
    def __init__(self, title, message, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(400, 300)
        # 去除默认的系统提示音
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        
        self.setStyleSheet("""
            QDialog { background-color: #2b2b2b; color: #ffffff; }
            QLabel { color: #ffffff; font-size: 14px; }
            QPushButton { background-color: #0e639c; color: white; border-radius: 4px; padding: 8px; font-weight: bold;}
            QPushButton:hover { background-color: #1177bb; }
            QTextEdit { background-color: #1e1e1e; color: #d4d4d4; border: 1px solid #3c3c3c; border-radius: 4px; padding: 10px; }
        """)
        
        layout = QVBoxLayout(self)
        
        title_label = QLabel(title)
        title_label.setStyleSheet("font-size: 18px; font-weight: bold; margin-bottom: 5px;")
        layout.addWidget(title_label)
        
        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        text_edit.setText(message)
        layout.addWidget(text_edit)
        
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        ok_btn = QPushButton("知道了")
        ok_btn.setFixedSize(100, 35)
        ok_btn.clicked.connect(self.accept)
        btn_layout.addWidget(ok_btn)
        layout.addLayout(btn_layout)

    def showEvent(self, event):
        # 禁绝 Windows 默认弹窗提示音
        event.accept()

# ==========================================
# 后台线程：微信自动回复
# ==========================================
class ListenerThread(QThread):
    status_signal = Signal(str)
    error_signal = Signal(str)
    log_signal = Signal(str)
    send_signal = Signal(str, str) 
    warn_signal = Signal(str)
    recover_signal = Signal()

    def __init__(self, settings, blacklist):
        super().__init__()
        self.settings = settings
        self.blacklist = set(blacklist)  
        self.listener = None
        self.last_reply_time = OrderedDict()
        self._is_running = True

    def run(self):
        self.status_signal.emit("正在检查微信运行状态...")
        wechat_running = False
        for proc in psutil.process_iter(['name']):
            try:
                if proc.info['name'] and proc.info['name'].lower() in ['wechat.exe', 'weixin.exe']:
                    wechat_running = True
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
                
        if not wechat_running:
            self.error_signal.emit("未检测到微信正在运行，请先登录微信！")
            return

        self.status_signal.emit("正在初始化微信数据库...")
        db = None
        try:
            db = WeChatDB()
            my_wxid = ""
            if hasattr(db, 'get_self_wxid'):
                my_wxid = db.get_self_wxid()
            
            if not my_wxid:
                my_wxid = self.settings.get("my_wxid", "")
                if not my_wxid:
                    self.error_signal.emit("无法自动获取 wxid，请前往【设置】页面手动填写。")
                    return
                self.log_signal.emit(f"使用配置账号 wxid: {my_wxid}")
            else:
                self.log_signal.emit(f"当前登录账号 wxid: {my_wxid}")
                
        except Exception as e:
            self.error_signal.emit(f"微信未登录或数据库无法解密：{e}")
            return

        self.status_signal.emit("正在启动监听器...")
        db_nick_fail_count = 0

        def on_message(msg, listener):
            nonlocal db_nick_fail_count
            if not self._is_running: return

            sender_username = msg.get("sender_username", "")
            chat_username = msg.get("username", "")

            if sender_username == my_wxid: return
            if chat_username.endswith("@chatroom"): return
            if chat_username in {"brandsessionholder", "brandservicesessionholder", "weixin"} or chat_username.startswith(("gh_", "biz_", "@")): return

            msg_type = msg.get("type", "")
            if msg_type in {"文件/链接/卡片", "转账", "红包", "文件", "链接", "小程序"}: return
            
            content_raw = msg.get("content", "")
            if re.search(r'<type>(49|2000|2001)</type>', content_raw): return

            msg_time = msg.get("create_time", 0)
            if not msg_time or (time.time() - msg_time) > self.settings["stale_seconds"]: 
                return

            temp_db = None
            try:
                temp_db = WeChatDB()
                sender_name = temp_db.get_nickname(chat_username)
                
                if db_nick_fail_count >= 20:
                    self.recover_signal.emit()
                db_nick_fail_count = 0
                
            except Exception as e:
                db_nick_fail_count += 1
                if db_nick_fail_count == 1 or db_nick_fail_count % 10 == 0:
                    self.log_signal.emit(f"获取昵称异常（已累计失败 {db_nick_fail_count} 次）: {e}")
                if db_nick_fail_count == 20 or (db_nick_fail_count > 20 and db_nick_fail_count % 50 == 0):
                    self.warn_signal.emit(f"连续 {db_nick_fail_count} 次获取昵称失败，自动回复可能失效！")
                return 
            finally:
                if temp_db is not None and hasattr(temp_db, 'close'):
                    try: temp_db.close()
                    except Exception: pass

            if sender_username in self.blacklist or sender_name in self.blacklist: return

            now = time.time()
            if sender_username in self.last_reply_time:
                if now - self.last_reply_time[sender_username] < self.settings["cooldown"]:
                    return

            self.last_reply_time[sender_username] = now
            self.last_reply_time.move_to_end(sender_username)
            if len(self.last_reply_time) > 500:
                self.last_reply_time.popitem(last=False)

            reply_text = random.choice(self.settings["replies"])
            self.log_signal.emit(f"准备回复 [{sender_name}]: {reply_text}")
            self.send_signal.emit(sender_name, reply_text)

        try:
            self.listener = Listener(db, interval=self.settings["interval"])
            self.listener.add_all(on_message, discover=True)
            self.listener.start()
            
            while self._is_running:
                time.sleep(0.5)
                
        except Exception as e:
            self.error_signal.emit(f"监听运行中发生异常：{e}")
        finally:
            if self.listener:
                try: self.listener.stop()
                except Exception: pass
            if db and hasattr(db, 'close'):
                try: db.close()
                except Exception: pass

    def stop(self):
        self._is_running = False

# ==========================================
# 计算器页面组件
# ==========================================
class CalculatorPage(QWidget):
    def __init__(self, back_callback):
        super().__init__()
        self.back_callback = back_callback
        self.history = []
        self.current_expression = ""
        self.just_evaluated = False
        self.init_ui()

    def init_ui(self):
        layout = QHBoxLayout(self)
        
        calc_layout = QVBoxLayout()
        
        top_bar = QHBoxLayout()
        back_btn = QPushButton("返回首页")
        back_btn.setFixedSize(80, 30)
        back_btn.clicked.connect(self.back_callback)
        top_bar.addWidget(back_btn)
        top_bar.addStretch()
        title = QLabel("轻量计算器")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        top_bar.addWidget(title)
        top_bar.addStretch()
        calc_layout.addLayout(top_bar)
        
        self.display = QLineEdit()
        self.display.setReadOnly(True)
        self.display.setAlignment(Qt.AlignRight)
        self.display.setStyleSheet("font-size: 32px; background-color: #1e1e1e; padding: 10px; border: 1px solid #3c3c3c;")
        self.display.setText("0")
        calc_layout.addWidget(self.display)
        
        grid = QGridLayout()
        grid.setSpacing(5)
        
        buttons = [
            ('C', 0, 0), ('(', 0, 1), (')', 0, 2), ('/', 0, 3),
            ('7', 1, 0), ('8', 1, 1), ('9', 1, 2), ('*', 1, 3),
            ('4', 2, 0), ('5', 2, 1), ('6', 2, 2), ('-', 2, 3),
            ('1', 3, 0), ('2', 3, 1), ('3', 3, 2), ('+', 3, 3),
            ('←', 4, 0), ('0', 4, 1), ('.', 4, 2), ('=', 4, 3) 
        ]
        
        for text, row, col in buttons:
            btn = QPushButton(text)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            if text == '←':
                btn.setStyleSheet("font-size: 20px; padding: 15px; background-color: #444444;")
            elif text == '=':
                btn.setStyleSheet("font-size: 20px; padding: 15px; background-color: #0e639c; font-weight: bold;")
            else:
                btn.setStyleSheet("font-size: 18px; padding: 15px;")
            btn.clicked.connect(lambda checked, t=text: self.on_button_click(t))
            grid.addWidget(btn, row, col)
            
        calc_layout.addLayout(grid)
        layout.addLayout(calc_layout, stretch=2)
        
        history_layout = QVBoxLayout()
        history_label = QLabel("历史记录")
        history_label.setStyleSheet("font-weight: bold; margin-bottom: 5px;")
        self.history_list = QListWidget()
        self.history_list.itemDoubleClicked.connect(self.use_history)
        history_layout.addWidget(history_label)
        history_layout.addWidget(self.history_list)
        layout.addLayout(history_layout, stretch=1)

    def on_button_click(self, text):
        if text == 'C':
            self.current_expression = ""
            self.display.setText("0")
            self.just_evaluated = False
        elif text == '←':
            if self.current_expression:
                self.current_expression = self.current_expression[:-1]
                if not self.current_expression:
                    self.display.setText("0")
                else:
                    self.display.setText(self.current_expression.replace('*', '×').replace('/', '÷'))
        elif text == '=':
            try:
                expr = self.current_expression.replace('×', '*').replace('÷', '/')
                if not expr: return
                tree = ast.parse(expr, mode='eval')
                result = safe_eval(tree)
                
                if isinstance(result, float):
                    result = round(result, 8)
                    if result.is_integer(): result = int(result)
                
                final_expr = f"{self.current_expression} = {result}"
                self.history.append(final_expr)
                self.history_list.addItem(final_expr)
                self.display.setText(str(result))
                self.current_expression = str(result)
                self.just_evaluated = True
            except ZeroDivisionError:
                self.display.setText("除数不能为零")
                self.current_expression = ""
            except Exception:
                self.display.setText("错误")
                self.current_expression = ""
        else:
            operators = {'+', '-', '*', '/'}
            if text in operators and self.current_expression and self.current_expression[-1] in operators:
                self.current_expression = self.current_expression[:-1] + text
            elif self.just_evaluated and text not in ['.', '+', '-', '*', '/']:
                self.current_expression = text
                self.just_evaluated = False
            else:
                if self.current_expression == "0" and text not in ['.', '+', '-', '*', '/']:
                    self.current_expression = text
                else:
                    self.current_expression += text
            
            self.display.setText(self.current_expression.replace('*', '×').replace('/', '÷'))

    def use_history(self, item):
        text = item.text()
        if " = " in text:
            result = text.split(" = ")[1]
            self.current_expression = result
            self.display.setText(result)
            self.just_evaluated = True

# ==========================================
# 课程表页面组件
# ==========================================
class SchedulePage(QWidget):
    def __init__(self, back_callback):
        super().__init__()
        self.back_callback = back_callback
        self.init_ui()
        self.load_data()

    def init_ui(self):
        layout = QVBoxLayout(self)
        
        top_bar = QHBoxLayout()
        back_btn = QPushButton("返回首页")
        back_btn.setFixedSize(80, 30)
        back_btn.clicked.connect(self.back_callback)
        top_bar.addWidget(back_btn)
        top_bar.addStretch()
        title = QLabel("课程表")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        top_bar.addWidget(title)
        top_bar.addStretch()
        
        save_btn = QPushButton("手动保存")
        save_btn.setFixedSize(80, 30)
        save_btn.clicked.connect(self.manual_save)
        top_bar.addWidget(save_btn)
        
        layout.addLayout(top_bar)

        periods = ["#", "早自习", "第一节", "第二节", "第三节", "第四节", 
                   "午自习", "第五节", "第六节", "第七节", "第八节", 
                   "晚自习1", "晚自习2", "晚自习3"]
        
        self.col_count = len(periods)
        self.row_count = 14 
        
        self.table = QTableWidget(self.row_count, self.col_count)
        self.table.setHorizontalHeaderLabels(periods)
        
        # 修改行表头样式：黑底白字
        self.table.verticalHeader().setVisible(True)
        self.table.verticalHeader().setStyleSheet("QHeaderView::section { background-color: #2d2d2d; color: white; font-weight: bold; }")
        self.table.verticalHeader().setDefaultSectionSize(40)
        
        self.table.horizontalHeader().setStyleSheet("QHeaderView::section { background-color: #2d2d2d; color: white; font-weight: bold; }")
        
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 80)  
        for i in range(1, self.col_count):
            self.table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Stretch) 
            
        self.table.setStyleSheet("""
            QTableWidget {
                background-color: #1e1e1e;
                color: white;
                gridline-color: #3c3c3c;
                font-size: 13px;
            }
            QTableWidget::item {
                padding: 2px;
            }
            QTableWidget::item:selected {
                background-color: #0e639c;
            }
        """)
        
        self.table.itemChanged.connect(self.on_item_changed)
        layout.addWidget(self.table)
        
        self.setup_table()

    def setup_table(self):
        days = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
        self.table.blockSignals(True) 
        
        for row in range(0, 14, 2):
            day_idx = row // 2
            day_name = days[day_idx]
            
            self.table.setSpan(row, 0, 2, 1) 
            item_day = QTableWidgetItem(day_name)
            item_day.setFlags(item_day.flags() & ~Qt.ItemIsEditable) 
            item_day.setTextAlignment(Qt.AlignCenter)
            item_day.setBackground(Qt.darkGray)
            self.table.setItem(row, 0, item_day)
            
            for col in range(1, self.col_count):
                item = QTableWidgetItem("")
                item.setTextAlignment(Qt.AlignCenter)
                self.table.setItem(row, col, item)
                
            for col in range(1, self.col_count):
                item = QTableWidgetItem("备注：")
                font = item.font()
                font.setPointSize(9)
                item.setFont(font)
                item.setForeground(Qt.gray)
                self.table.setItem(row + 1, col, item)
                
        self.table.blockSignals(False)

    def on_item_changed(self, item):
        if self.table.signalsBlocked():
            return
        self.save_data()

    def manual_save(self):
        self.save_data()
        # 播放系统默认“星号/提示”成功音效
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
        dialog = CustomDialog("保存成功", "课程表数据已成功手动保存到本地文件。", self)
        dialog.exec()

    def save_data(self):
        data = []
        for row in range(0, 14, 2):
            row_data = []
            for col in range(1, self.col_count):
                item_course = self.table.item(row, col)
                item_note = self.table.item(row+1, col)
                course_text = item_course.text() if item_course else ""
                note_text = item_note.text() if item_note else ""
                row_data.append({"course": course_text, "note": note_text})
            data.append(row_data)
            
        try:
            with open(SCHEDULE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=4)
        except Exception as e:
            print(f"保存课程表失败: {e}")

    def load_data(self):
        if not os.path.exists(SCHEDULE_FILE):
            return
        try:
            with open(SCHEDULE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            
            self.table.blockSignals(True)
            for row in range(0, 14, 2):
                day_idx = row // 2
                if day_idx >= len(data): break
                
                for col_idx in range(self.col_count - 1):
                    col = col_idx + 1
                    item_course = self.table.item(row, col)
                    item_note = self.table.item(row + 1, col)
                    
                    if item_course and item_note:
                        # 容错处理：如果读到的是字符串（旧版本数据），就跳过
                        cell_data = data[day_idx][col_idx]
                        if isinstance(cell_data, dict):
                            item_course.setText(cell_data.get("course", ""))
                            item_note.setText(cell_data.get("note", "备注："))
            self.table.blockSignals(False)
        except Exception as e:
            print(f"读取课程表失败: {e}")

# ==========================================
# 自动回复页面
# ==========================================
class AutoReplyPage(QWidget):
    def __init__(self, main_window, back_callback):
        super().__init__()
        self.main_window = main_window
        self.back_callback = back_callback
        self.settings = main_window.settings
        self.thread = None
        self.is_listening = False
        self._error_shown = False
        self._thread_unrecoverable = False
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        
        top_bar = QHBoxLayout()
        back_btn = QPushButton("返回首页")
        back_btn.setFixedSize(80, 30)
        back_btn.clicked.connect(self.back_callback)
        top_bar.addWidget(back_btn)
        top_bar.addStretch()
        title = QLabel("微信自动回复")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        top_bar.addWidget(title)
        top_bar.addStretch()
        layout.addLayout(top_bar)

        top_layout = QHBoxLayout()
        self.switch_label = QLabel("当前状态：在线 (不监听)")
        self.switch_label.setStyleSheet("font-size: 18px; font-weight: bold; color: #4caf50;")
        self.toggle_btn = QPushButton("开启离线监听")
        self.toggle_btn.setFixedSize(150, 40)
        self.toggle_btn.clicked.connect(self.toggle_listening)
        
        info_btn = QPushButton("功能信息")
        info_btn.setFixedSize(100, 40)
        info_btn.setStyleSheet("background-color: #555555;")
        info_btn.clicked.connect(lambda: self.show_info_dialog(first_time=False))
        
        top_layout.addWidget(self.switch_label)
        top_layout.addStretch()
        top_layout.addWidget(self.toggle_btn)
        top_layout.addWidget(info_btn)
        layout.addLayout(top_layout)

        self.tabs = QTabWidget()
        self.tab_log = QWidget()
        self.tab_blacklist = QWidget()
        self.tab_settings = QWidget()
        self.tabs.addTab(self.tab_log, "运行日志")
        self.tabs.addTab(self.tab_blacklist, "黑名单")
        self.tabs.addTab(self.tab_settings, "设置")
        layout.addWidget(self.tabs)

        log_layout = QVBoxLayout(self.tab_log)
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        log_layout.addWidget(self.log_text)
        
        self.logger = logging.getLogger("AutoReply")
        self.logger.setLevel(logging.INFO)
        self.handler = LogSignalHandler(self.main_window.ui_log_signal)
        self.handler.setFormatter(logging.Formatter('%(asctime)s - %(message)s', datefmt='%H:%M:%S'))
        self.logger.addHandler(self.handler)
        self.main_window.ui_log_signal.connect(self.append_log)

        bl_layout = QVBoxLayout(self.tab_blacklist)
        self.bl_list = QListWidget()
        self.bl_input = QLineEdit()
        self.bl_input.setPlaceholderText("输入要拉黑的昵称或 wxid")
        btn_add = QPushButton("添加")
        btn_del = QPushButton("删除选中")
        btn_add.clicked.connect(self.add_blacklist)
        btn_del.clicked.connect(self.del_blacklist)
        
        bl_btn_layout = QHBoxLayout()
        bl_btn_layout.addWidget(self.bl_input)
        bl_btn_layout.addWidget(btn_add)
        bl_layout.addWidget(self.bl_list)
        bl_layout.addLayout(bl_btn_layout)
        bl_layout.addWidget(btn_del)

        set_layout = QVBoxLayout(self.tab_settings)
        
        # 【修改点 2】：给 QGroupBox 显式指定白色标题
        form_group = QGroupBox("基础设置")
        form_group.setStyleSheet("QGroupBox { color: #ffffff; font-weight: bold; }")
        form_layout = QFormLayout(form_group)
        
        self.wxid_input = QLineEdit()
        self.wxid_input.setPlaceholderText("如果自动获取失败，请手动填入您的 wxid")
        self.wxid_input.setText(self.settings.get("my_wxid", ""))
        
        self.spin_interval = QDoubleSpinBox()
        self.spin_interval.setRange(1.0, 60.0)
        self.spin_interval.setDecimals(1)
        self.spin_interval.setValue(self.settings["interval"])
        
        self.spin_cooldown = QSpinBox()
        self.spin_cooldown.setRange(0, 3600)
        self.spin_cooldown.setValue(self.settings["cooldown"])
        
        self.spin_stale = QSpinBox()
        self.spin_stale.setRange(10, 3600)
        self.spin_stale.setValue(self.settings["stale_seconds"])
        
        form_layout.addRow("我的 wxid:", self.wxid_input)
        form_layout.addRow("检测间隔 (秒):", self.spin_interval)
        form_layout.addRow("冷却时间 (秒):", self.spin_cooldown)
        form_layout.addRow("过期消息阈值 (秒):", self.spin_stale)
        
        # 【修改点 2】：给 QGroupBox 显式指定白色标题
        reply_group = QGroupBox("随机回复池 (一行一句)")
        reply_group.setStyleSheet("QGroupBox { color: #ffffff; font-weight: bold; }")
        reply_layout = QVBoxLayout(reply_group)
        self.reply_edit = QTextEdit()
        self.reply_edit.setText("\n".join(self.settings["replies"]))
        reply_layout.addWidget(self.reply_edit)
        
        btn_save_settings = QPushButton("保存设置")
        btn_save_settings.clicked.connect(self.save_settings)
        
        set_layout.addWidget(form_group)
        set_layout.addWidget(reply_group)
        set_layout.addWidget(btn_save_settings)

        self.refresh_blacklist()

    def append_log(self, msg):
        self.log_text.append(msg)

    def execute_send(self, sender_name, reply_text):
        try:
            pyperclip.copy(reply_text)
            
            pyautogui.hotkey('ctrl', 'f')
            time.sleep(0.5)
            
            pyperclip.copy(sender_name)
            pyautogui.hotkey('ctrl', 'v')
            time.sleep(0.5)
            pyautogui.press('enter')
            time.sleep(0.5)
            
            # 4. 粘贴回复内容并发送
            pyperclip.copy(reply_text)
            pyautogui.hotkey('ctrl', 'v')
            time.sleep(0.2)
            pyautogui.press('enter')
            
            self.append_log(f"已触发发送: {sender_name} (结果以微信为准)")
        except Exception as e:
            self.append_log(f"发送异常: {e}")

    def toggle_listening(self):
        if not self.is_listening:
            if self._thread_unrecoverable:
                QMessageBox.critical(self, "错误", "上次监听线程异常未退出，请重启软件后再试！")
                return
            if self.thread is not None and self.thread.isRunning():
                QMessageBox.critical(self, "错误", "上次监听线程尚未完全退出，请稍候再试！")
                return

            replies_check = [line.strip() for line in self.reply_edit.toPlainText().split("\n") if line.strip()]
            if not replies_check:
                QMessageBox.warning(self, "警告", "回复池不能为空！请至少设置一条回复内容再启动。")
                return

            self.is_listening = True
            self._error_shown = False
            self.save_settings(silent=True)
            
            self.toggle_btn.setText("停止监听")
            self.toggle_btn.setStyleSheet("background-color: #a12d2d;")
            self.switch_label.setText("状态：离线 (监听中)")
            self.switch_label.setStyleSheet("font-size: 18px; font-weight: bold; color: #ff9800;")
            
            self.thread = ListenerThread(self.settings, self.load_blacklist())
            self.thread.status_signal.connect(self.append_log)
            self.thread.error_signal.connect(self.on_thread_error)
            self.thread.log_signal.connect(self.append_log)
            self.thread.send_signal.connect(self.execute_send)
            self.thread.warn_signal.connect(self.on_thread_warn)
            self.thread.recover_signal.connect(self.on_thread_recover)
            self.thread.start()
        else:
            self.stop_listening(blocking=True)

    def _update_ui_stopped(self):
        self.toggle_btn.setText("开启离线监听")
        self.toggle_btn.setStyleSheet("")
        self.toggle_btn.setEnabled(True)
        self.switch_label.setText("状态：在线 (不监听)")
        self.switch_label.setStyleSheet("font-size: 18px; font-weight: bold; color: #4caf50;")

    def stop_listening(self, blocking=True):
        self.is_listening = False
        self.toggle_btn.setEnabled(False)
        self.toggle_btn.setText("正在停止...")
        
        if self.thread:
            self.thread.stop()
            if blocking:
                self.append_log("正在安全停止监听，请稍候...")
                if not self.thread.wait(5000):
                    self.append_log("[警告] 监听线程停止超时，强制结束。")
                    self.thread.terminate()
                    if not self.thread.wait(2000):
                        self.append_log("[警告] 线程强制结束失败，保留引用防崩溃。建议重启软件。")
                        self._thread_unrecoverable = True
                    else:
                        self.thread = None
                else:
                    self.thread = None
            else:
                pass
            
        self._update_ui_stopped()
        if blocking:
            self.append_log("监听已完全停止。")

    def on_thread_warn(self, warn_msg):
        self.append_log(f"[严重警告] {warn_msg}")
        self.switch_label.setText("状态：监听异常")
        self.switch_label.setStyleSheet("font-size: 18px; font-weight: bold; color: #f44336;")

    def on_thread_recover(self):
        self.append_log("[恢复] 数据库读取恢复正常，自动回复功能已可用。")
        self.switch_label.setText("状态：离线 (监听中)")
        self.switch_label.setStyleSheet("font-size: 18px; font-weight: bold; color: #ff9800;")

    def on_thread_error(self, err_msg):
        self.append_log(f"[错误] {err_msg}")
        self.is_listening = False
        
        if self.thread:
            self.thread.stop()
            if not self.thread.wait(5000):
                self.thread.terminate()
                if not self.thread.wait(2000):
                    self.append_log("[警告] 线程强制结束失败，保留引用防崩溃。")
                    self._thread_unrecoverable = True
                else:
                    self.thread = None
            else:
                self.thread = None
            
        self._update_ui_stopped()
        
        if not self._error_shown:
            self._error_shown = True
            QMessageBox.critical(self, "错误", err_msg)

    def refresh_blacklist(self):
        self.bl_list.clear()
        for item in self.load_blacklist():
            self.bl_list.addItem(item)

    def add_blacklist(self):
        text = self.bl_input.text().strip()
        if text:
            bl = self.load_blacklist()
            if text not in bl:
                bl.append(text)
                self.save_blacklist(bl)
                self.refresh_blacklist()
                self.bl_input.clear()

    def del_blacklist(self):
        item = self.bl_list.currentItem()
        if item:
            bl = self.load_blacklist()
            if item.text() in bl:
                bl.remove(item.text())
                self.save_blacklist(bl)
                self.refresh_blacklist()

    def save_settings(self, silent=False):
        self.settings["my_wxid"] = self.wxid_input.text().strip()
        self.settings["interval"] = self.spin_interval.value()
        self.settings["cooldown"] = self.spin_cooldown.value()
        self.settings["stale_seconds"] = self.spin_stale.value()
        
        replies = [line.strip() for line in self.reply_edit.toPlainText().split("\n") if line.strip()]
        if not replies:
            if not silent:
                QMessageBox.warning(self, "警告", "回复池不能为空，已自动填入默认回复。")
            replies = ["暂时离开，无法回复消息"]
            
        self.settings["replies"] = replies
        
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, ensure_ascii=False, indent=4)
            if not silent:
                QMessageBox.information(self, "成功", "设置已保存！")
        except Exception as e:
            if not silent:
                QMessageBox.warning(self, "错误", f"保存失败: {e}")

    def load_blacklist(self):
        try:
            if not os.path.exists(BLACKLIST_FILE): return []
            with open(BLACKLIST_FILE, "r", encoding="utf-8") as f:
                return [line.strip() for line in f if line.strip()]
        except Exception as e:
            self.append_log(f"读取黑名单失败: {e}")
            return []

    def save_blacklist(self, items):
        try:
            with open(BLACKLIST_FILE, "w", encoding="utf-8") as f:
                for item in items: f.write(item + "\n")
        except Exception as e:
            self.append_log(f"保存黑名单失败: {e}")

    def show_info_dialog(self, first_time=False):
        title = "功能信息"
        intro_text = "本工具基于本地数据库静默监听，提供微信离线自动回复功能。支持自定义随机回复池、防轰炸冷却、黑名单管理，并自动拦截群聊及危险消息。"
        notice_text = (
            "【注意事项】\n"
            "1. 微信主窗口必须保持打开（不可最小化到系统托盘）。\n"
            "2. 启动监听前请确认微信已登录。\n"
            "3. 请务必将微信的【发送快捷键】设置为【Enter】。\n"
            "4. 脚本不会回复启动前积压的旧消息。\n"
            "5. 监听期间请勿在微信内新建群聊或添加联系人。\n"
            "6. 发送结果以微信内实际是否收到为准。"
        )
        dialog = CustomDialog(title, f"【产品介绍】\n{intro_text}\n\n{notice_text}", self)
        dialog.exec()

    def cleanup(self):
        if self.thread and self.thread.isRunning():
            self.thread.stop()
            if not self.thread.wait(5000):
                self.thread.terminate()
                if not self.thread.wait(2000):
                    _ORPHAN_THREADS.append(self.thread)
        if hasattr(self, 'logger') and hasattr(self, 'handler'):
            self.logger.removeHandler(self.handler)
        try:
            self.main_window.ui_log_signal.disconnect(self.append_log)
        except (TypeError, RuntimeError):
            pass


# ==========================================
# 主窗口 / 首页
# ==========================================
class MainWindow(QMainWindow):
    ui_log_signal = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("教师一站式工具百宝箱")
        self.resize(750, 650)
        self.settings = self.load_config()
        self._last_cols = 2

        self.setStyleSheet("""
            QMainWindow { background-color: #2b2b2b; color: #ffffff; }
            QLabel { color: #ffffff; font-size: 14px; }
            QPushButton { background-color: #0e639c; color: white; border-radius: 4px; padding: 8px; font-weight: bold;}
            QPushButton:hover { background-color: #1177bb; }
            QPushButton:disabled { background-color: #555555; color: #888888; }
            QLineEdit, QSpinBox, QDoubleSpinBox, QTextEdit, QListWidget, QTableWidget { 
                background-color: #1e1e1e; color: #d4d4d4; border: 1px solid #3c3c3c; border-radius: 4px; padding: 4px;
            }
            QTabWidget::pane { border: 1px solid #3c3c3c; }
            QTabBar::tab { background: #2d2d2d; padding: 8px 20px; color: white;}
            QTabBar::tab:selected { background: #0e639c; }
            QScrollArea { border: none; background-color: transparent; }
        """)

        self.stacked_widget = QStackedWidget()
        self.setCentralWidget(self.stacked_widget)

        self.home_page = self.create_home_page()
        self.auto_reply_page = AutoReplyPage(self, self.go_home)
        self.calculator_page = CalculatorPage(self.go_home)
        self.schedule_page = SchedulePage(self.go_home)

        self.stacked_widget.addWidget(self.home_page)
        self.stacked_widget.addWidget(self.auto_reply_page)
        self.stacked_widget.addWidget(self.calculator_page)
        self.stacked_widget.addWidget(self.schedule_page)

    def create_home_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(15, 15, 15, 15)

        top_bar = QFrame()
        top_bar.setStyleSheet("QFrame { border: 1px solid #3c3c3c; border-radius: 6px; background-color: #333333; }")
        top_bar.setFixedHeight(60)
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(15, 0, 15, 0)
        
        title_label = QLabel("教师一站式工具百宝箱")
        title_label.setStyleSheet("font-size: 18px; font-weight: bold; border: none; background: transparent;")
        
        info_btn = QPushButton("产品信息")
        info_btn.setFixedSize(80, 30)
        info_btn.setStyleSheet("background-color: #555555; border: none;")
        # 【修改点 1】使用深色自定义弹窗
        info_btn.clicked.connect(lambda: CustomDialog("产品信息", "这是一个集成了多种实用功能的教师工具百宝箱。\n目前包含微信自动回复、轻量计算器、课程表等功能。\n\n【开发计划】\n后续将逐步上线自定义表格、日程表等新功能。", self).exec())
        
        settings_btn = QPushButton("设置")
        settings_btn.setFixedSize(60, 30)
        settings_btn.setStyleSheet("background-color: #555555; border: none;")
        # 【修改点 1】使用深色自定义弹窗
        settings_btn.clicked.connect(lambda: CustomDialog("全局设置", "百宝箱全局设置功能暂未开放，敬请期待。", self).exec())

        top_layout.addWidget(title_label)
        top_layout.addStretch()
        top_layout.addWidget(info_btn)
        top_layout.addWidget(settings_btn)

        layout.addWidget(top_bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_content = QWidget()
        self.grid_layout = QGridLayout(scroll_content)
        self.grid_layout.setSpacing(20)
        self.grid_layout.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        
        scroll.setWidget(scroll_content)
        layout.addWidget(scroll)

        self.features = [
            {"name": "微信离线自动回复", "available": True, "action": self.go_auto_reply},
            {"name": "轻量计算器", "available": True, "action": self.go_calculator},
            {"name": "课程表", "available": True, "action": self.go_schedule},
            {"name": "自定义表格", "available": False, "action": None},
            {"name": "敬请期待新功能", "available": False, "action": None},
            {"name": "敬请期待新功能", "available": False, "action": None},
        ]

        self.update_grid()
        return page

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'grid_layout'):
            new_cols = 2 if self.width() < 850 else 3
            if new_cols != self._last_cols:
                self._last_cols = new_cols
                self.update_grid()

    def update_grid(self):
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        cols = self._last_cols

        for i, feature in enumerate(self.features):
            row = i // cols
            col = i % cols
            
            btn = QPushButton()
            btn.setMinimumHeight(120)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            
            if feature["available"]:
                btn.setText(feature["name"])
                btn.clicked.connect(feature["action"])
                btn.setStyleSheet("""
                    QPushButton { 
                        font-size: 16px; 
                        font-weight: bold; 
                        border: 1px solid #3c3c3c; 
                        border-radius: 8px; 
                        background-color: #2d2d2d;
                    }
                    QPushButton:hover { background-color: #3e3e3e; border: 1px solid #0e639c; }
                """)
            else:
                btn.setText(feature["name"])
                btn.setEnabled(False)
                btn.setStyleSheet("""
                    QPushButton { 
                        font-size: 14px; 
                        color: #777777; 
                        border: 1px dashed #3c3c3c; 
                        border-radius: 8px; 
                        background-color: #252525;
                    }
                """)
            
            self.grid_layout.addWidget(btn, row, col)

    def go_home(self):
        if self.stacked_widget.currentWidget() == self.auto_reply_page:
            self.auto_reply_page.stop_listening(blocking=False)
        self.stacked_widget.setCurrentWidget(self.home_page)

    def go_auto_reply(self):
        self.stacked_widget.setCurrentWidget(self.auto_reply_page)

    def go_calculator(self):
        self.stacked_widget.setCurrentWidget(self.calculator_page)
        
    def go_schedule(self):
        self.stacked_widget.setCurrentWidget(self.schedule_page)

    def load_config(self):
        default_config = {"interval": 5.0, "cooldown": 30, "stale_seconds": 60, "replies": ["暂时离开，无法回复消息"], "my_wxid": ""}
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                    default_config.update(json.load(f))
            except Exception: pass
        return default_config

    def closeEvent(self, event):
        if hasattr(self, 'auto_reply_page'):
            self.auto_reply_page.cleanup()
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    font = QFont("Microsoft YaHei", 10)
    app.setFont(font)

    window = MainWindow()
    window.show()
    sys.exit(app.exec())