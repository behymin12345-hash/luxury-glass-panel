<div dir="rtl">

# Luxury Glass Admin — پنل مدیریت لوکس پاسارگارد

یک پنل مدیریت فارسی، راست‌چین و شیشه‌ای (Glassmorphism) برای [PasarGuard](https://github.com/PasarGuard/panel) — سبک، سریع و بدون هیچ وابستگی خارجی: فرانت‌اند JavaScript خالص و بک‌اند Python خالص (فقط کتابخانه استاندارد).

![داشبورد](docs/screenshots/dashboard.svg)

## امکانات

- **داشبورد زنده** — آمار کاربران، آنلاین‌ها، CPU/RAM/دیسک واقعی سرور، نمودار فعالیت، توزیع وضعیت، گیج منابع و نمودار رشد ثبت‌نام ۱۴ روز اخیر؛ همه لحظه‌ای و بدون رفرش
- **ضریب مصرف کاربر** — برای هر کاربر ضریب جدا بگذار (مثلاً ×۲ یعنی هر ۱ گیگ مصرف واقعی، ۲ گیگ کم شود؛ ×۰٫۵ یعنی نصف)
- **ضریب مصرف ادمین (اوپراتور)** — ضریب را روی ادمین بگذار تا روی همه کاربرهایی که ساخته یا می‌سازد خودکار اعمال شود
- **مدیریت ادمین‌ها** — ساخت ادمین با نقش و سقف حجم، تغییر سقف حجم مثل کاربر، فعال/غیرفعال، حذف
- **مدیریت کاربران** — جستجو، فیلتر وضعیت، تغییر حجم، ریست مصرف، HWID، خروجی Excel
- **سرور و نودها** — وضعیت نودها، گروه‌ها، اینباندها، هاست‌ها و نقش‌های ادمین
- **مقصدها و محدودیت‌ها** — آمار دامنه‌های مقصد از لاگ Xray و محدودیت سایت برای هر کاربر
- **تنظیمات پیشرفته** — حالت تاریک/روشن/سیستم، ۸ رنگ آماده + کالر پیکر، فارسی/English با RTL/LTR، فونت (وزیرمتن، شبنم، ساحل، Inter...)، سایدبار جمع‌شونده، افکت‌ها؛ ذخیره روی سرور و حساب هر ادمین
- **PWA** — قابل نصب مثل اپ روی گوشی و کامپیوتر
- جستجوی سریع با **Ctrl+K**، ساعت و تاریخ شمسی زنده

![مدیریت ادمین‌ها](docs/screenshots/admins.svg)
![تنظیمات پیشرفته](docs/screenshots/settings.svg)

## پیش‌نیازها

- سرور لینوکس با PasarGuard نصب‌شده (پنل روی پورت ۸۰۰۰)
- Python 3.10+ (بدون هیچ پکیج اضافه)
- nginx برای سرو کردن فرانت‌اند و پروکسی API
- یک API Key از پنل پاسارگارد (بخش API Keys)

## نصب سریع

```bash
git clone https://github.com/behymin12345-hash/luxury-glass-panel.git
cd luxury-glass-panel
sudo bash install.sh
```

اسکریپت نصب از شما این‌ها را می‌پرسد: دامنه پنل، آدرس پنل پاسارگارد و API Key. بعد خودش بک‌اند را به‌صورت سرویس systemd بالا می‌آورد و کانفیگ nginx می‌سازد. در پایان فقط کافی است برای دامنه‌تان گواهی SSL بگیرید:

```bash
sudo certbot --nginx -d panel.example.com
```

## نصب دستی

۱. فایل‌ها را کپی کنید:

```bash
sudo mkdir -p /opt/luxury-panel /var/www/luxury-panel
sudo cp backend/*.py /opt/luxury-panel/
sudo cp frontend/* /var/www/luxury-panel/
```

۲. API Key پاسارگارد را در فایل امن بگذارید (هرگز داخل کد نگذارید):

```bash
echo "YOUR_PASARGUARD_API_KEY" | sudo tee /root/.pg_api_key
sudo chmod 600 /root/.pg_api_key
```

۳. سرویس بک‌اند را بسازید (نمونه آماده در `deploy/luxury-panel.service`):

```bash
sudo cp deploy/luxury-panel.service deploy/luxury-collector.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now luxury-panel luxury-collector
```

۴. nginx را تنظیم کنید (نمونه آماده در `deploy/nginx.conf.example`) و SSL بگیرید.

## تنظیمات (متغیرهای محیطی)

| متغیر | پیش‌فرض | توضیح |
|---|---|---|
| `PG_BASE_URL` | `https://127.0.0.1:8000` | آدرس پنل پاسارگارد |
| `PG_API_KEY_FILE` | `/root/.pg_api_key` | فایل حاوی API Key |
| `PANEL_HOST` / `PANEL_PORT` | `127.0.0.1` / `18080` | آدرس بک‌اند |
| `PANEL_DATA_DIR` | `/opt/luxury-panel` | محل دیتابیس‌های پنل |
| `PG_DB_CONTAINER` | `pasarguard-timescaledb-1` | کانتینر دیتابیس پاسارگارد |
| `PG_NODE_CONTAINER` | `node` | کانتینر نود اصلی |
| `XRAY_ACCESS_LOG` | `/var/lib/pg-node/access.log` | لاگ دسترسی Xray برای بخش مقصدها |

نمونه کامل در `.env.example` است.

## نکته‌های مهم

- ورود به پنل با همان نام کاربری و رمز ادمین پاسارگارد انجام می‌شود.
- ضریب مصرف هر دقیقه بررسی و اعمال می‌شود و فقط از لحظه تنظیم به بعد حساب می‌شود؛ ریست یا تمدید کاربر، مبنا را از نو می‌گذارد و گذشته را دوباره حساب نمی‌کند.
- بخش «مقصدها» فقط ترافیک نود اصلی (همان سرور) را می‌بیند، چون لاگ Xray فقط همان‌جا نوشته می‌شود.
- API Key فقط سمت سرور می‌ماند و هرگز به مرورگر نمی‌رسد.

## ساختار پروژه

```
backend/    بک‌اند Python (بدون وابستگی) + کالکتور مقصدها
frontend/   HTML/CSS/JS خالص + PWA
deploy/     نمونه systemd و nginx
docs/       اسکرین‌شات‌ها
install.sh  نصب خودکار
```

## مجوز

MIT — آزادانه استفاده و تغییر دهید.

</div>
