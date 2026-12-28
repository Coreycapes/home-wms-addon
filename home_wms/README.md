# Home WMS

Home WMS is a self-hosted home warehouse management system designed to run seamlessly inside Home Assistant. It helps you organize groceries and household supplies across nested storage zones and bins, add items through barcode lookups, receipt parsing, or product photos, track expiration and post-opening freshness dates, generate compact QR labels for containers and leftovers, log price history, suggest meals from ingredients on hand, and automatically sync low-stock items to your Home Assistant to-do and shopping lists.

## Installation (Home Assistant Add-on)
1. In Home Assistant, open **Settings → Add-ons → Add-on Store → `⋮` → Repositories** and add this repository URL.
2. Install **Home WMS**, click **Start**, and enable **Show in sidebar**.
3. Open **Home WMS → Settings** to select your target Home Assistant `todo.*` shopping list and configure an optional AI provider (**Google Gemini** or **Local Ollama**) and label printer bridge.
