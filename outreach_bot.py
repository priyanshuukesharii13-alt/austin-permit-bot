import json
import os
import re
import smtplib
import time
import requests
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText

API_URL = "https://data.austintexas.gov/resource/3syk-w9eu.json"
CLIENTS_FILE = "clients.json"
MAX_DAILY_EMAILS = 6
DELAY_SECONDS = 35

BLOCKED_DOMAINS = (
    "duckduckgo.com", "google.com", "gstatic.com", "yelp.com", "yellowpages.com",
    "angi.com", "homeadvisor.com", "thumbtack.com", "bbb.org", "facebook.com",
    "instagram.com", "twitter.com", "x.com", "linkedin.com", "youtube.com",
    "wix.com", "wixpress.com", "squarespace.com", "godaddy.com", "wordpress.com",
    "sentry.io", "cloudflare.com", "example.com", "domain.com", "email.com",
    "yoursite.com", "wastemanagement.com", "wm.com", "republicservices.com",
)
BLOCKED_PREFIXES = ("noreply", "no-reply", "donotreply", "privacy", "legal", "webmaster", "abuse", "postmaster")
BAD_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".pdf")


def business_days_between(start_str, end_dt):
    if not start_str:
        return 999
    start_dt = datetime.strptime(start_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    days = 0
    cur = start_dt + timedelta(days=1)
    while cur.date() <= end_dt.date():
        if cur.weekday() < 5:
            days += 1
        cur += timedelta(days=1)
    return days


def auto_discover_clients(clients):
    pending = [c for c in clients if c.get("status") == "active" and int(c.get("step", 0)) == 0]
    if len(pending) >= MAX_DAILY_EMAILS:
        return clients

    print(f"Pending leads low ({len(pending)} left). Searching for new Austin/TX buyers...")
    existing_emails = {c["email"].strip().lower() for c in clients if c.get("email")}

    queries = [
        ('"dumpster rental" "Austin TX" "@gmail.com" OR "info@"', "dumpster"),
        ('"roll off dumpster" "Round Rock" OR "Cedar Park" "@gmail.com" OR "info@"', "dumpster"),
        ('"post construction cleaning" "Austin TX" "@gmail.com" OR "info@"', "cleaning"),
        ('"commercial cleaning" "Round Rock" OR "Georgetown TX" "@gmail.com" OR "info@"', "cleaning"),
    ]

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36"
    }
    added = 0

    for query, category in queries:
        if added >= 15:
            break
        try:
            resp = requests.post(
                "https://html.duckduckgo.com/html/",
                data={"q": query},
                headers=headers,
                timeout=20,
            )
            found = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", resp.text)
            for raw_email in found:
                email = raw_email.strip().lower().rstrip(".")
                if email in existing_emails or any(email.endswith(ext) for ext in BAD_EXTS):
                    continue
                local_part, _, domain = email.partition("@")
                if not domain or any(b in domain for b in BLOCKED_DOMAINS):
                    continue
                if any(local_part.startswith(p) for p in BLOCKED_PREFIXES):
                    continue

                if domain in ("gmail.com", "yahoo.com", "outlook.com", "hotmail.com"):
                    company_name = "Local Operator"
                else:
                    brand = domain.split(".")[0].replace("-", " ").replace("_", " ").title()
                    company_name = brand if len(brand) >= 3 else "Local Operator"

                clients.append({
                    "company": company_name,
                    "contact": "team",
                    "email": email,
                    "category": category,
                    "status": "active",
                    "step": 0,
                    "last_sent": "",
                })
                existing_emails.add(email)
                added += 1
                print(f"Auto-discovered new buyer: {email} ({category})")
                if added >= 15:
                    break
            time.sleep(3)
        except Exception as e:
            print(f"Discovery search skipped: {e}")

    print(f"Auto-discovery added {added} new buyers.")
    return clients


def fetch_top_hooks():
    now = datetime.now(timezone.utc)
    for days_back in (3, 7, 14):
        start_date = (now - timedelta(days=days_back)).strftime("%Y-%m-%dT00:00:00.000")
        params = {
            "$where": f"issue_date >= '{start_date}' AND permit_class_mapped = 'Commercial'",
            "$order": "issue_date DESC",
            "$limit": 120,
        }
        resp = requests.get(API_URL, params=params, timeout=30)
        resp.raise_for_status()
        raw = resp.json()

        demo_leads = []
        build_leads = []

        for item in raw:
            work_class = str(item.get("work_class") or "").strip()
            permit_type = str(item.get("permit_type_desc") or "").strip()
            desc = str(item.get("description") or "").strip()
            zip_code = str(item.get("original_zip") or "Austin").strip()
            sqft = item.get("total_new_add_sq_ft") or item.get("total_existing_bldg_sq_ft") or ""
            val = item.get("total_job_valuation") or ""

            low_all = f"{work_class} {permit_type} {desc}".lower()
            if not any(k in low_all for k in ("new", "remodel", "demolition", "addition", "finish out")):
                continue

            size_tag = ""
            try:
                if sqft and float(sqft) >= 3000:
                    size_tag = f"{int(float(sqft)):,} SF "
                elif val and float(val) >= 100000:
                    size_tag = f"${int(float(val)):,} "
            except ValueError:
                pass

            short_desc = " ".join(desc.split())[:85].rstrip(".,;:")
            if not short_desc:
                short_desc = f"{work_class} commercial project"

            lead_obj = {
                "zip": zip_code,
                "headline": f"{size_tag}{short_desc} in {zip_code}".strip(),
            }

            if "demolition" in low_all or "demo" in low_all:
                demo_leads.append(lead_obj)
            else:
                build_leads.append(lead_obj)

        if demo_leads or build_leads:
            d_list = demo_leads + build_leads
            c_list = build_leads + demo_leads
            return {
                "dumpster": (d_list[0], d_list[1] if len(d_list) > 1 else d_list[0]),
                "cleaning": (c_list[0], c_list[1] if len(c_list) > 1 else c_list[0]),
            }

    return None


def build_email(client, lead_pair):
    contact = client.get("contact", "team").strip()
    company = client.get("company", "team").strip()

    if contact.lower() != "team":
        greeting = f"Hi {contact},"
    elif company.lower() in ("team", "local operator"):
        greeting = "Hi team,"
    else:
        greeting = f"Hi {company} team,"

    category = client.get("category", "dumpster")
    step = int(client.get("step", 0))
    lead1, lead2 = lead_pair

    if category == "cleaning":
        need_line = "that will need rough and final post-construction cleanup soon"
        followup_need = "needing post-construction final detailing"
    else:
        need_line = "that is going to need heavy roll-off container capacity right away"
        followup_need = "requiring immediate roll-off dumpster service"

    if step == 0:
        subject = f"Quick question re: {lead1['headline'][:52]}"
        body = (
            f"{greeting}\n\n"
            f"Noticed a major commercial permit just hit the City of Austin system — "
            f"{lead1['headline']} {need_line}.\n\n"
            f"Want me to send over the GC's direct phone number so you can quote it before they lock in a vendor?\n\n"
            f"Best,\n"
            f"Priyanshu"
        )
    elif step == 1:
        subject = f"Re: {lead1['headline'][:48]}"
        body = (
            f"{greeting}\n\n"
            f"Quick bump in case this got buried — another commercial permit also just cleared in Austin "
            f"({lead2['headline']}) {followup_need}.\n\n"
            f"Happy to pass along the GC contact details if your schedule has room for another job this week. Just reply \"yes\" and I'll send it over.\n\n"
            f"Best,\n"
            f"Priyanshu"
        )
    else:
        subject = "Closing the loop — Austin commercial permits"
        body = (
            f"{greeting}\n\n"
            f"I know mornings get busy in the field, so I won't keep bugging your inbox.\n\n"
            f"If you ever want early heads-up on new Austin commercial builds with direct GC phone numbers, just reply \"send\" anytime.\n\n"
            f"Best,\n"
            f"Priyanshu"
        )

    return subject, body


def main():
    with open(CLIENTS_FILE, "r", encoding="utf-8") as f:
        clients = json.load(f)

    clients = auto_discover_clients(clients)

    now = datetime.now(timezone.utc)
    today_str = now.strftime("%Y-%m-%d")

    due_indices = []
    for idx, c in enumerate(clients):
        if c.get("status") != "active":
            continue
        step = int(c.get("step", 0))
        elapsed = business_days_between(c.get("last_sent", ""), now)
        if step == 0:
            due_indices.append((1, idx))
        elif step == 1 and elapsed >= 3:
            due_indices.append((0, idx))
        elif step == 2 and elapsed >= 4:
            due_indices.append((0, idx))

    due_indices.sort()
    batch = [idx for _, idx in due_indices[:MAX_DAILY_EMAILS]]

    if not batch:
        print("No clients due for outreach today.")
        with open(CLIENTS_FILE, "w", encoding="utf-8") as f:
            json.dump(clients, f, indent=2)
        return

    hooks = fetch_top_hooks()
    if not hooks:
        print("No fresh Austin commercial permits found. Skipping outreach.")
        return

    sender = "".join((os.environ.get("OUTREACH_EMAIL") or os.environ["SENDER_EMAIL"]).split())
    app_password = "".join((os.environ.get("OUTREACH_APP_PASSWORD") or os.environ["SENDER_APP_PASSWORD"]).split())

    sent_count = 0
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(sender, app_password)

        for i, idx in enumerate(batch):
            client = clients[idx]
            cat = client.get("category", "dumpster")
            subject, body = build_email(client, hooks[cat])

            msg = MIMEText(body, "plain", "utf-8")
            msg["Subject"] = subject
            msg["From"] = f"Priyanshu <{sender}>"
            msg["To"] = client["email"]

            try:
                server.sendmail(sender, client["email"], msg.as_string())
                new_step = int(client.get("step", 0)) + 1
                clients[idx]["step"] = new_step
                clients[idx]["last_sent"] = today_str
                if new_step >= 3:
                    clients[idx]["status"] = "completed"
                sent_count += 1
                print(f"[{sent_count}/{len(batch)}] Sent step {new_step} to {client['company']} ({client['email']})")
            except Exception as e:
                print(f"Failed for {client['email']}: {e}")

            if i < len(batch) - 1:
                time.sleep(DELAY_SECONDS)

    with open(CLIENTS_FILE, "w", encoding="utf-8") as f:
        json.dump(clients, f, indent=2)

    print(f"Outreach autopilot finished. Total sent today: {sent_count}")


if __name__ == "__main__":
    main()