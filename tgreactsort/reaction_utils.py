"""Shared message links and reaction labels for the CLI and local application."""
import re


def _message_link(target_channel, entity, message_id):
    raw = re.sub(r'^(https?://)?(t\.me/|telegram\.me/)', '', target_channel.strip())
    raw = raw.lstrip('@')
    if raw.startswith('s/'):
        raw = raw[2:]
    if raw.startswith('c/'):
        parts = raw.split('/')
        entity_id = parts[1] if len(parts) > 1 and parts[1] else getattr(entity, 'id', 'Unknown')
        return f"https://t.me/c/{entity_id}/{message_id}"
    slug = raw.split('/')[0].split('?')[0]
    if slug and not slug.lstrip("-").isdigit() and not slug.startswith('+'):
        return f"https://t.me/{slug}/{message_id}"
    username = getattr(entity, 'username', None)
    if username:
        return f"https://t.me/{username}/{message_id}"
    return f"https://t.me/c/{getattr(entity, 'id', 'Unknown')}/{message_id}"


async def _reaction_label(client, rxn, cache):
    from telethon.errors import FloodWaitError, FloodPremiumWaitError
    from telethon.tl.types import ReactionPaid
    from telethon.tl.functions.messages import GetCustomEmojiDocumentsRequest

    if isinstance(rxn, ReactionPaid):
        return '⭐'
    emoticon = getattr(rxn, 'emoticon', None)
    if emoticon:
        return emoticon
    doc_id = getattr(rxn, 'document_id', None)
    if not doc_id:
        return str(rxn)
    if doc_id not in cache:
        try:
            docs = await client(GetCustomEmojiDocumentsRequest(document_id=[doc_id]))
            alt = next((getattr(a, 'alt', None) for a in docs[0].attributes if getattr(a, 'alt', None)), None)
            cache[doc_id] = alt or f'custom emoji {doc_id}'
        except (FloodWaitError, FloodPremiumWaitError):
            raise
        except Exception:
            cache[doc_id] = f'custom emoji {doc_id}'
    return cache[doc_id]


