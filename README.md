# Radar de Glitches MX

Monitor automatizado de errores de precio (caídas bruscas, ceros faltantes y descuentos anómalos) en **20 tiendas TOP de e-commerce en México** (10 VTEX + 10 Shopify) + **Error Fares de vuelos desde México**, diseñado para operar 24/7 a **costo $0**.

## Arquitectura (Fases 1, 2 y 3)
- **Fase 1 — Extracción ética "Página 1" + Filtro Matemático ($0):**
  - `scrapers/vtex.py`: Conector VTEX con soporte automático para Intelligent Search y Legacy Catalog API (`price_asc`, `discount_desc`, `newest`).
  - `scrapers/shopify.py`: Conector Shopify a nivel de variante (`/collections/<handle>/products.json` y `/products.json`).
  - `detector/math_filter.py`: Scoring compuesto (0–100) con detección de caída ≥65% vs mediana histórica / `list_price`, patrón de cero faltante (~10x / ~100x / ~1000x), filtro de accesorios y modo bootstrap.
  - `data/radar.db`: SQLite local 100% compatible con Cloudflare D1 (`products`, `price_history`, `anomalies`, `store_health`, `flight_deals`).
- **Fase 2 — IA Semántica + Telegram + Escudo Profeco:**
  - `detector/ai_filter.py`: Evalúa **únicamente** candidatos matemáticos con Gemini Free Tier (`GEMINI_API_KEY`, `GEMINI_MODEL`) devolviendo JSON estricto.
  - `notifier/telegram.py`: Dispara alertas inmediatas cuando `is_real_glitch=true` y `confidence >= 75` con botón directo de compra y captura adjunta.
  - `evidence/capture.py`: **Escudo Profeco** — cuando `confidence >= 80`, guarda JSON crudo + captura de pantalla completa con Playwright (headless) con banner de fecha/hora UTC + hash **SHA-256** del paquete.
- **Fase 3 — Vuelos Error Fares + Nube $0 (GitHub Actions + Cloudflare D1 + Pages):**
  - `scrapers/flights_rss.py`: Monitorea Secret Flying y FlyerTalk Premium Fare Deals filtrando aeropuertos de México (`MEX`, `NLU`, `TLC`, `CUN`, `GDL`, `MTY`, `MID`).
  - `.github/workflows/radar.yml`: Ejecución automática cada 15 minutos con caché de historial SQLite y sincronización a Cloudflare D1.
  - `dashboard/`: Interfaz web oscura minimalista lista para Cloudflare Pages (`dashboard/functions/api/[[path]].js`) o modo local (`dashboard_server.py`).

---

## 1. Uso local rápido

```bash
pip install -r requirements.txt
playwright install chromium
cp .env.example .env
# Edita .env con tu GEMINI_API_KEY, TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID
```

Comandos principales:
```bash
# Auditar en vivo las 20 tiendas
python3 main.py --probe

# Correr extracción real Página 1 + Fase 2 + Vuelos RSS + Reporte
python3 main.py --run --flights --report

# Probar el flujo completo (Math + Gemini + Playwright Escudo Profeco + Telegram)
# sobre un producto REAL guardado en SQLite sin contaminar la base de datos:
python3 main.py --dry-run-alert

# Levantar el dashboard web en modo local leyendo data/radar.db
python3 dashboard_server.py
```

---

## 2. Configurar Cloudflare D1 (Plan Gratuito)

```bash
# 1. Instala Wrangler y autentícate
npm install -g wrangler
wrangler login

# 2. Crea la base de datos D1
wrangler d1 create radar-glitches-mx
# Copia el database_id que imprime en consola

# 3. Aplica el esquema SQL remoto
wrangler d1 execute radar-glitches-mx --remote --file=schema_d1.sql
```

Crea un API Token en Cloudflare Dashboard → **My Profile → API Tokens → Create Token** con permiso `Account -> D1 -> Edit` y guarda:
- `CLOUDFLARE_ACCOUNT_ID`
- `CLOUDFLARE_D1_DATABASE_ID`
- `CLOUDFLARE_API_TOKEN`

---

## 3. Configurar Secretos en GitHub Actions (Cron cada 15 min)

En tu repositorio de GitHub ve a **Settings → Secrets and variables → Actions → New repository secret** (o usa `gh secret set`):

```bash
gh secret set GEMINI_API_KEY
gh secret set GEMINI_MODEL --body "gemini-2.5-flash"
gh secret set TELEGRAM_BOT_TOKEN
gh secret set TELEGRAM_CHAT_ID
gh secret set CLOUDFLARE_ACCOUNT_ID
gh secret set CLOUDFLARE_D1_DATABASE_ID
gh secret set CLOUDFLARE_API_TOKEN
```

Una vez configurados, `.github/workflows/radar.yml` se ejecutará automáticamente cada 15 minutos y también podrás lanzarlo manualmente desde la pestaña **Actions**.

---

## 4. Desplegar el Dashboard en Cloudflare Pages (Plan Gratuito)

```bash
# Despliega la carpeta dashboard/ (incluye functions/api/[[path]].js)
wrangler pages project create radar-glitches-mx
wrangler pages deploy dashboard --project-name=radar-glitches-mx
```

Por último, enlaza tu base D1 al proyecto de Pages:
1. En Cloudflare Dashboard → **Workers & Pages → `radar-glitches-mx` → Settings → Bindings**.
2. Agrega un **D1 database binding** con nombre de variable **`DB`** apuntando a `radar-glitches-mx`.
3. Vuelve a desplegar (`wrangler pages deploy dashboard --project-name=radar-glitches-mx`) y tu dashboard estará en vivo con las 4 vistas: **Radar en vivo**, **Salud de tiendas**, **Vuelos Error Fares** y **Configuración**.
