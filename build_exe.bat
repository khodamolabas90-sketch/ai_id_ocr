@echo off
REM این فایل را روی ویندوز و داخل همین پوشه اجرا کنید تا فایل exe ساخته شود.
REM پیش‌نیاز: پایتون ۳٫۱۰ به بالا نصب باشد.

echo در حال نصب پکیج‌های مورد نیاز...
pip install -r requirements.txt

echo در حال ساخت فایل exe...
pyinstaller --noconfirm --onefile --console ^
  --name "IDOcrApp" ^
  --add-data "templates;templates" ^
  --add-data "static;static" ^
  --hidden-import "tkinter" ^
  --collect-all google.genai ^
  --collect-all openai ^
  --collect-all anthropic ^
  --collect-all pillow_heif ^
  --collect-all jdatetime ^
  app.py

echo.
echo ساخت به پایان رسید. فایل exe داخل پوشه dist قرار دارد: dist\IDOcrApp.exe
pause
