# راهنمای اتصال Google Drive

## آنچه لازم است

اتصال Drive مستقل از API Key مدل‌های Gemini/OpenAI/Claude است. برای پوشه
خصوصی، برنامه به یک OAuth Client متعلق به خود بهره‌بردار نیاز دارد و فقط
مجوز زیر را درخواست می‌کند:

```text
https://www.googleapis.com/auth/drive.readonly
```

این مجوز اجازه خواندن فایل‌ها را می‌دهد؛ برنامه فایل یا پوشه‌ای در Drive
ایجاد، ویرایش یا حذف نمی‌کند.

## ساخت فایل Desktop OAuth

1. وارد Google Cloud Console شوید و پروژه مناسب را انتخاب یا ایجاد کنید.
2. Google Drive API را برای پروژه فعال کنید.
3. OAuth consent screen را تنظیم کنید. اگر برنامه در حالت Testing است، حساب
   Google استفاده‌کننده را در فهرست Test users قرار دهید.
4. یک OAuth Client با Application type برابر **Desktop app** بسازید.
5. فایل JSON همان Client را دانلود و در محل امن نگهداری کنید.

مرجع رسمی:
[OAuth 2.0 برای برنامه‌های دسکتاپ](https://developers.google.com/identity/protocols/oauth2/native-app).

## اتصال در AI ID OCR

1. با حسابی که مجوز `manage_settings` دارد وارد شوید.
2. در «اجرای پردازش»، منبع Google Drive را انتخاب کنید.
3. فایل JSON مرحله قبل را با «انتخاب JSON» مشخص کنید.
4. «اتصال به Google» را بزنید.
5. در مرورگر، حساب درست را انتخاب و دسترسی فقط‌خواندنی را تأیید کنید.
6. وقتی وضعیت «متصل» شد، لینک پوشه Drive یا شناسه آن را وارد کنید.
7. «بررسی پوشه» را بزنید؛ نام پوشه و تعداد تصاویر باید نمایش داده شود.

نمونه لینک قابل قبول:

```text
https://drive.google.com/drive/folders/FOLDER_ID
```

تصاویر باید مستقیماً داخل همان پوشه باشند. پیمایش خودکار زیرپوشه‌ها عمداً
انجام نمی‌شود تا محدوده پردازش قابل پیش‌بینی باشد.

## محل نگهداری

- `google_drive_token.json`: refresh/access token محلی؛ محرمانه است.
- `_ai_id_ocr_drive\<job>\original`: نسخه دریافت‌شده تصاویر.
- `_ai_id_ocr_drive\<job>\jpeg`: JPEGهای بهینه‌ای که به مدل ارسال می‌شوند.

توکن و تصاویر در Git نادیده گرفته می‌شوند، اما رمزگذاری داخلی ندارند. ACL
پوشه نصب، BitLocker/EFS و سیاست حذف دوره‌ای را متناسب با حساسیت مدارک اعمال
کنید. برای پایان دسترسی، دکمه «قطع اتصال» را بزنید تا توکن سمت Google لغو و
فایل محلی حذف شود.

## Shared Drive

درخواست‌های فهرست و دانلود با `supportsAllDrives` و
`includeItemsFromAllDrives` سازگارند. حساب Google متصل همچنان باید دسترسی
خواندن پوشه Shared Drive را داشته باشد.

مراجع رسمی:

- [فهرست فایل‌ها با files.list](https://developers.google.com/workspace/drive/api/reference/rest/v3/files/list)
- [دانلود محتوای فایل با files.get و alt=media](https://developers.google.com/workspace/drive/api/guides/manage-downloads)
- [پشتیبانی Shared Drive](https://developers.google.com/workspace/drive/api/guides/enable-shareddrives)

## رفع خطا

- `redirect_uri_mismatch`: فایل باید از Client نوع Desktop app باشد؛ Client
  وب مناسب این جریان نیست.
- 401 یا `invalid_grant`: اتصال را قطع و دوباره تأیید کنید.
- 403 یا Folder not found: حساب متصل به پوشه دسترسی ندارد یا Drive API در
  پروژه فعال نیست.
- صفر تصویر: فرمت‌ها را بررسی کنید و مطمئن شوید فایل‌ها مستقیم در همان پوشه
  هستند.
- فایل بزرگ: سقف ایمن دانلود هر تصویر ۱۰۰ MB است.
