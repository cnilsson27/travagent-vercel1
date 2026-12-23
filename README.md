# TravAgent – Vercel-projekt

Komplett Vercel-struktur med statisk frontend (`public/index.html`), Python serverless API (`/api/travdata`), schemalagd cron (`/api/cron`) och deterministisk budget-hook (exakt **192,00 kr**).

## Struktur
```
.
├── vercel.json          # Routing + Cron Jobs (11:00 & 17:30 UTC)
├── requirements.txt     # Python-beroenden
├── api/
│   ├── travdata.py      # GET /api/travdata – levererar JSON till frontend
│   └── cron.py          # GET /api/cron – körs på schema med CRON_SECRET
└── public/
    ├── index.html       # Responsiv radbyggare (läser /api/travdata)
    └── data.json        # Startdata (V75 Bollnäs & V64 Århus)
```

## Driftsättning på Vercel
1. Pusha hela mappen till ett nytt GitHub-repo.
2. Gå till **vercel.com → Add New → Project** och importera repot.
3. Under **Settings → Environment Variables**, lägg in:
   - `CRON_SECRET` (valfri lång slumpmässig sträng – Vercel skickar den som `Authorization: Bearer <secret>`)
   - `ANTHROPIC_API_KEY` (när du kopplar in LLM-agenten i `api/cron.py`)
4. Klicka **Deploy**.

## Verifiering
- Öppna `https://<ditt-projekt>.vercel.app/` → ska visa radbyggaren med `Live via /api/travdata`.
- Öppna `https://<ditt-projekt>.vercel.app/api/travdata` → ska returnera ren JSON.
- Testa cron manuellt:
  ```bash
  curl -H "Authorization: Bearer $CRON_SECRET" https://<ditt-projekt>.vercel.app/api/cron
  ```
