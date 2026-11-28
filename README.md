# Qızıl/Gümüş AI Komanda Botu (XAUUSD / XAGUSD)

Telegram-a siqnal və səhər analizi göndərir. **Əməliyyat açmır.** Hamısı pulsuz səviyyələrlə işləyir.

## Komanda
| Analitik | Nəyə baxır | Data |
|---|---|---|
| Texniki | trend, BOS/CHoCH/sweep, RSI, ATR, FVG, M5+H1 | Twelve Data, `scan_gold`, `entry_gold` |
| Giriş/Çıxış | giriş, SL, TP, RR, lot, risk | `exit_gold`, `size_gold`, `risk_gold` |
| Xəbər | başlıqlar, FOMC/CPI/NFP təqvimi | `news_gold`, `events.json` |
| Dollar | DXY + US10Y, qızıla təsiri | Yahoo, `scan_gold.macro_context` |
| Fundamental | real gəlir, Fed faizi, inflyasiya | FRED (pulsuz key) |
| Order flow | delta, divergensiya, absorption, POC/VA, VWAP | Yahoo həcmli fyuçers (PROXY) |
| Baş analitik | hamısını + 10 000 simulyasiyanı birləşdirir | `timemachine_gold`, AI |

AI (Gemini, pulsuz) yalnız şərh və VETO verir. Giriş/SL/TP/lot rəqəmlərini kod hesablayır. AI açarı yoxdursa qayda rejimi işləyir.

## Axın
1. Hər 5 dəq (UTC 07-17): M5-də BOS/SWEEP tetikləyicisi axtarılır.
2. Plan (SL/TP) → lot → `risk_gold` yoxlayır. BLOCK olsa AI çağırılmır.
3. PASS olsa: 6 analitik + 10 000 simulyasiya + baş analitik. Komanda uyğunluğu bal və qərarı dəyişir (bal -20..+20).
4. Final bal ≥ 80 və qərar TAKE olsa Telegram-a gedir. SL/TP çatanda ayrıca mesaj gəlir.
5. Hər gün 06:45 UTC: səhər analizi (ssenari + təklif plan).

## Quraşdırma
1. Öz fayllarını (`entry_gold`, `exit_gold`, `risk_gold`, `size_gold`, `alerts_gold`, `news_gold`, `scan_gold`, `timemachine_gold`) `bot.py`-ın yanına at.
2. Pulsuz key-lər:
   - Telegram: @BotFather (token), @userinfobot (chat id)
   - Twelve Data: twelvedata.com (`TWELVEDATA_API_KEY`)
   - Gemini: aistudio.google.com/apikey (`GEMINI_API_KEY`)
   - FRED (opsional): fred.stlouisfed.org → My Account → API Keys (`FRED_API_KEY`)
3. Yerli test: `.env.example` → `.env` doldur → `python bot.py --test` → `python bot.py --briefing --dry-run` → `python bot.py --dry-run --force`.
4. GitHub repo yarat, push et, Settings → Secrets → Actions-a 5 key-i əlavə et.
5. Actions → gold-signal-bot → Run workflow → mode `test`.

## Dürüst məhdudiyyətlər
- **Order flow real deyil.** Pulsuz bid/ask footprint yoxdur. Fyuçers (GC=F) həcmindən təxmini delta hesablanır.
- **10 000 simulyasiya proqnoz deyil.** Keçmiş şamları təsadüfi qarışdırır. Adətən "başabaş yaxınlığı" göstərir, çünki bazar effektivdir. Real üstünlüyü "Tarix" sətri (eyni qayda keçmişdə nə etdi) göstərir.
- **AI hesablama yox, şərh edir.** Xəbər başlıqlarını səhv şərh edə bilər.
- **Model adları dəyişə bilər.** `config.json → llm.models` siyahısını AI Studio-dakı cari adlarla yenilə. Pulsuz limitlər də dəyişə bilər.
- Yahoo rəsmi API deyil, bəzən bloklaya bilər: bu halda bot həmin hissəsiz davam edir və mesajda göstərir.
- GitHub cron 5-15 dəq gecikə bilər. Private repo-da ayda 2000 dəq limit var; public-də limitsizdir.
- Bal sistemi və komanda çəkiləri (`config.json → team.weights`) heuristikadır, sübut olunmayıb. Demo hesabda sına.
- Heç bir bot qazanc zəmanəti vermir. Siqnallar maliyyə məsləhəti deyil.
