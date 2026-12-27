import asyncio
import getpass
import json
import os
from pathlib import Path
from telethon import TelegramClient

async def main():
    os.umask(0o077)
    api_id = 39835956
    api_hash = getpass.getpass('Paste your App api_hash (hidden): ').strip()
    if len(api_hash) != 32 or any(c not in '0123456789abcdefABCDEF' for c in api_hash):
        raise SystemExit('Invalid API hash format. Copy the API hash from my.telegram.org/apps.')
    client = TelegramClient('session_name', api_id, api_hash)
    try:
        await client.start()
        if await client.is_user_authorized():
            Path('config.json').write_text(json.dumps({'API_ID':api_id,'API_HASH':api_hash}))
            print('\nLogin successful. Return to ChatGPT to continue the test.')
    finally:
        await client.disconnect()

asyncio.run(main())
