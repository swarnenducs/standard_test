"""Look and feel: white + purple / magenta, matching the Ontology-Fabric NL2SQL UI
(Ontrology-Fabric/ui/nl2sql_ui/theme.py). Change PURPLE / MAGENTA here to rebrand.
"""

from __future__ import annotations

import gradio as gr

PURPLE = "#7B2FA0"
MAGENTA = "#C0137A"

purple = gr.themes.Color(c50="#F6EEFA", c100="#ECDDF4", c200="#D9BBE9", c300="#C196DA", c400="#A466C6",
                         c500="#8F45B4", c600=PURPLE, c700="#662689", c800="#511E6D", c900="#3E1754",
                         c950="#280E37", name="brand_purple")
magenta = gr.themes.Color(c50="#FDEEF6", c100="#FAD7EA", c200="#F4ADD3", c300="#EC7DB8", c400="#DE4597",
                          c500="#CE2186", c600=MAGENTA, c700="#9C0F63", c800="#7A0C4E", c900="#5C093B",
                          c950="#3B0526", name="brand_magenta")


def theme() -> gr.themes.Base:
    """Gradio Soft theme with the brand palette."""
    return gr.themes.Soft(primary_hue=purple, secondary_hue=magenta, neutral_hue=gr.themes.colors.gray).set(
        body_background_fill="#FFFFFF",
        block_background_fill="#FFFFFF",
        button_primary_background_fill=f"linear-gradient(90deg, {PURPLE}, {MAGENTA})",
        button_primary_background_fill_hover="linear-gradient(90deg, #662689, #9C0F63)",
        button_primary_text_color="#FFFFFF",
        button_secondary_border_color=PURPLE,
        button_secondary_text_color=PURPLE,
        color_accent=MAGENTA,
        link_text_color=PURPLE,
    )


CSS = f"""
.app-header {{
  background: linear-gradient(90deg, {PURPLE} 0%, {MAGENTA} 100%);
  color: #FFFFFF; border-radius: 12px; padding: 12px 18px;
}}
.app-header h2, .app-header p, .app-header code {{ color: #FFFFFF !important; margin: 0; }}
.app-header code {{ background: rgba(255,255,255,0.18) !important; }}
.env-badge {{
  display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 0.8em; font-weight: 600;
  background: #FFFFFF; color: {PURPLE}; margin-left: 8px;
}}
.env-badge.env-api {{
  background: rgba(255,255,255,0.2); color: #FFFFFF; border: 1px solid rgba(255,255,255,0.45);
}}
.api-activity {{
  font-family: ui-monospace, Consolas, monospace; font-size: 0.82em;
  color: {PURPLE}; background: #F6EEFA; border: 1px solid #D9BBE9;
  border-radius: 8px; padding: 8px 12px; margin: 4px 0 10px 0;
}}
.status-badge {{
  display: inline-block; padding: 1px 10px; border-radius: 999px; font-size: 0.78em; font-weight: 700;
  letter-spacing: 0.02em; border: 1px solid transparent;
}}
.status-success {{ background: #DCFCE7; color: #166534; border-color: #86EFAC; }}
.status-partial {{ background: #FEF3C7; color: #92400E; border-color: #FCD34D; }}
.status-gap {{ background: #FEE2E2; color: #991B1B; border-color: #FCA5A5; }}
.status-error {{ background: #FFEDD5; color: #9A3412; border-color: #FDBA74; }}
.prompt-list label {{ font-size: 0.85em; }}
"""
