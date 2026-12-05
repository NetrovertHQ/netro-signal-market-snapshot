# Hooking it into a Telegram bot

This is how Netro Signal wires it in. The bot's own verdict code is not touched.

## Token check (any path that builds a check card)

```python
import cgsnap

snap = cgsnap.safe_prefetch(token, chain)          # starts in the background, before the slow safety check
g = gate.gate(token, chain)                          # the bot's own verdict, unchanged
text = cgsnap.safe_attach(card_text(g), snap, g)     # adds the block if it's ready within 2.5s
buttons = cgsnap.buttons(snap, g)                    # [] or one row: Why it moved / Dev sell alert
```

`safe_*` never raise. If CoinGecko is slow or down, the card goes out exactly as before.

## Buttons

| callback_data | handler |
|---|---|
| `mv:<mint>` | `cgmove.on_tap(chat, data)` returns `(html, retry_button_or_None)` |
| `dw:a:<mint>` / `dw:s:` / `dw:q:` / `dw:x:` / `dw:l` | `devwatch.on_tap(chat, data)` returns `(html, buttons, "edit" or "send")` |
| `dw:c:<mint>` | run the bot's normal check card again |

## Background watcher

```python
devwatch.start(lambda chat, html, buttons: bot.send(chat, html, buttons), log)
```

It runs on its own thread every ~75s and never touches the bot's alert sending.
