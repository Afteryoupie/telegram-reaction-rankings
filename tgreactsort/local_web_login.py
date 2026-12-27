import asyncio
import html
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError

os.umask(0o077)
runner = asyncio.Runner()
client = None
phone = ''
api_hash = ''
phone_code_hash = ''
stage = 'credentials'
message = ''

def page():
    fields = {
        'credentials': '<label>API Hash<input name="hash" type="password" required autocomplete="off"></label><label>手機號碼（含國碼）<input name="phone" type="tel" placeholder="+886..." required></label>',
        'code': '<label>Telegram 登入驗證碼<input name="code" inputmode="numeric" type="password" required autocomplete="one-time-code"></label>',
        'password': '<label>兩步驟驗證密碼<input name="password" type="password" required></label>',
        'done': '<p>登入成功！請返回 Codex 告訴我，繼續測試。</p>',
    }
    body = fields[stage]
    if stage != 'done':
        body = '<form method="post">' + body + '<button type="submit">繼續</button></form>'
    return ('<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Telegram 本機登入</title><style>body{font:17px system-ui;background:#f1f5f9;color:#172033;margin:0;display:grid;place-items:center;min-height:100vh}main{width:min(420px,85vw);background:white;padding:32px;border-radius:18px;box-shadow:0 10px 40px #17203315}h1{font-size:24px}label{display:block;margin:20px 0}input{box-sizing:border-box;width:100%;margin-top:8px;padding:12px;border:1px solid #a9bacb;border-radius:8px;font:inherit}button{background:#1677b9;color:white;border:0;border-radius:8px;padding:13px 24px;font:inherit}p{line-height:1.55}.notice{color:#9e3b24}</style><main><h1>Telegram 帳號登入</h1><p>憑證僅儲存在這台電腦的測試目錄。</p><p class="notice">'+html.escape(message)+'</p>'+body+'</main></html>').encode()

async def login(fields):
    global client, phone, api_hash, phone_code_hash, stage, message
    message = ''
    if stage == 'credentials':
        api_hash = fields.get('hash', '').strip()
        phone = fields.get('phone', '').strip()
        if len(api_hash) != 32 or any(c not in '0123456789abcdefABCDEF' for c in api_hash):
            message = 'API Hash 格式不正確，請從官方頁面的 Copy 按鈕複製。'
            return
        if client:
            await client.disconnect()
        client = TelegramClient('session_name', 39835956, api_hash)
        await client.connect()
        if not await client.is_user_authorized():
            sent = await client.send_code_request(phone)
            phone_code_hash = sent.phone_code_hash
            stage = 'code'
            return
    elif stage == 'code':
        try:
            await client.sign_in(phone=phone, code=fields.get('code','').strip(), phone_code_hash=phone_code_hash)
        except SessionPasswordNeededError:
            stage = 'password'
            return
    elif stage == 'password':
        await client.sign_in(password=fields.get('password',''))
    if await client.is_user_authorized():
        Path('config.json').write_text(json.dumps({'API_ID':39835956,'API_HASH':api_hash}))
        await client.disconnect()
        stage = 'done'

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        data = page()
        self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(data)
    def do_POST(self):
        global message
        fields = {k:v[0] for k,v in parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode()).items()}
        try:
            runner.run(login(fields))
        except Exception as e:
            message = f'登入未完成（{type(e).__name__}）。請確認資料後重試。'
        self.send_response(303)
        self.send_header('Location','/')
        self.end_headers()

HTTPServer(('127.0.0.1', 18764), Handler).serve_forever()
