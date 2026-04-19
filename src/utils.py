import difflib
import os
import requests
import streamlit as st

def generate_html_diff(old_yaml, new_yaml):
    """Generates an HTML Git-style diff for Streamlit."""
    old_lines = old_yaml.splitlines()
    new_lines = new_yaml.splitlines()
    
    diff = difflib.ndiff(old_lines, new_lines)
    
    html = "<div style='font-family: monospace; background-color: #1e1e1e; padding: 10px; border-radius: 5px; color: #d4d4d4;'>"
    for line in diff:
        if line.startswith('+ '):
            html += f"<div style='color: #4CAF50; background-color: rgba(76, 175, 80, 0.1);'>+ {line[2:]}</div>"
        elif line.startswith('- '):
            html += f"<div style='color: #F44336; background-color: rgba(244, 67, 54, 0.1);'>- {line[2:]}</div>"
        elif line.startswith('? '):
            continue # Skip the indicator lines
        else:
            html += f"<div>  {line[2:]}</div>"
    html += "</div>"
    
    return html

def send_webhook_notification(service_name, pr_url, reasoning):
    """Sends a notification to Slack/Discord via Webhook."""
    webhook_url = os.getenv("WEBHOOK_URL")
    if not webhook_url:
        st.warning("Webhook URL not found in .env (WEBHOOK_URL). Skipping notification.")
        return

    payload = {
        "content": f"🚀 **AI Automator Alert** \n New compliance PR created for {service_name}! \n **Reason:** {reasoning} \n 🔗 View PR: {pr_url}",
        "text": f"🚀 **AI Automator Alert** \n New compliance PR created for {service_name}! \n **Reason:** {reasoning} \n 🔗 View PR: {pr_url}"
    }

    try:
        response = requests.post(webhook_url, json=payload, timeout=5)
        response.raise_for_status()
    except Exception as e:
        st.warning(f"Failed to send webhook notification: {str(e)}")
