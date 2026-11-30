---
title: Spyne GTM
emoji: 🚗
colorFrom: blue
colorTo: gray
sdk: gradio
sdk_version: 6.32.0
python_version: "3.13"
app_file: app.py
pinned: false
short_description: Agentic GTM platform demo for car dealerships
---

# Spyne GTM (demo)

An agentic go-to-market platform for car dealerships, covering research, ICP scoring,
grounded drafting with approval, a safety gate, replies, a knowledge graph and analytics.
The source code is at https://github.com/achu-narayana/SPYNE-GTM.

The platform pages need a password. The dealers here are invented (`.test` domains), and
no email goes to real dealers.

Secrets for this Space (Settings, then Variables and secrets):
- `GTM_APP_PASSWORD` is required.
- `GROQ_API_KEY`, `GEMINI_API_KEY` and `OPENROUTER_API_KEY` are optional; without them a
  template writer is used.
- `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` and `EXA_API_KEY` are
  optional.
- `GTM_USER_AGENT` is needed for live audits of real websites.
