# TravAgent (Vercel)

Automatiserad V75/V64-radbyggare och AI-agent byggd for Vercel Serverless Functions (endast Python standardbibliotek – inga externa pip-paket kravs).

## Miljovariabler i Vercel
- `GEMINI_API_KEY` (primar AI-agent, standardmodell `gemini-2.5-flash`)
- `ANTHROPIC_API_KEY` (valfri reserv om Gemini saknas)
- `GITHUB_TOKEN` + `GITHUB_REPO` (t.ex. `cnilsson27/travagent-vercel1`) for permanent sparning av `public/data.json`
- `CRON_SECRET` (endast ASCII-tecken, for `/api/cron`)
- `AGENT_SECRET` (valfri, skyddar `POST /api/run-agent` och `POST /api/save-coupon`)

## Endpoints
- `GET /api/travdata` – hamtar aktuell `public/data.json`
- `GET /api/cron` – schemalagd uppdatering (11:00 och 17:30 UTC)
- `POST /api/run-agent` – kor ATG API + kallkontroll + AI-agent + 192 kr-hook + GitHub-sparning
- `POST /api/save-coupon` – sparar manuella val/strykningar till GitHub efter 192 kr-kontroll
