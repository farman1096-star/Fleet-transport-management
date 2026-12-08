# Fleet & Transport Management System

Responsive Flask web application with SQLite for local use and PostgreSQL support for hosted multi-user use. Includes installable-app metadata for mobile browsers.

## What's new (v4 Professional upgrade)
- Owner/administrator account **Farman Ali** (cannot be deleted or disabled)
- Enroll unlimited users; roles: Administrator, Manager, Operator, Viewer, or Custom per-module rights (View/Add/Edit/Delete)
- Vehicle types: Bus, Hiace, Coaster, Car, Jeep, Other (specify) with seating capacity, insurance and fitness expiry alerts
- Bootstrap 5 dashboard: charts, KPI cards, dark mode, collapsible sidebar, sortable tables, modal forms
- CSRF protection, login lock after 5 failures, password change, audit log
- Existing databases are upgraded automatically on first start
- Added Driver Management: CNIC, licence number/expiry, joining date, salary and status
- Added Trip & Dispatch Management: vehicle/driver/route allocation, trip timings, odometer and trip status
- Added Vendor / Contractor directory with contact and service details
- Added Transport Expenses & Billing: vehicle/vendor, expense category, PKR amount and payment status
- Added Transport Complaints: employee/vehicle, complaint assignment, status and resolution
- Added Vehicle Documents register: registration, insurance, fitness, permit and expiry dates
- Dashboard now includes today's trips, monthly expenses, open complaints and driver licence expiry alerts

## Modules
- Dashboard: vehicle, active employee, attendance, maintenance and current-month fuel summary
- Bus / vehicle master records
- Employee records
- Routes and pickup/drop points
- Employee, route and bus mapping
- Bus attendance, in/out times and overtime
- Vehicle logbook with odometer readings and calculated distance in reports
- Routine and non-routine maintenance work orders with overdue dashboard alerts
- Fuel card management and monthly limits
- Fuel transactions with automatic amount calculation (litres x rate)
- Driver records and licence expiry monitoring
- Trip scheduling / dispatch log with driver, vehicle and route allocation
- Vendor and contractor records
- Expense vouchers, contractor bills and payment tracking
- Employee transport complaint tracking and resolution
- Vehicle document register and document expiry dates
- Monthly fuel, attendance, maintenance, vehicle mileage, trip and expense summaries
- User management with administrator and operator roles

## Added office-use functions
- Edit existing records
- Search records in each module
- Export module data to CSV (opens in Microsoft Excel)
- Download a PDF summary report
- Administrator-only SQLite database backup download
- Basic validation: ending odometer cannot be below starting odometer; fuel amount is calculated automatically
- Responsive mobile layout and PWA install metadata

## Local test
Requires Python 3.10+:
```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python app.py
```
Open http://127.0.0.1:5000. Initial owner login: `farman` / `Farman@123` (administrator: Farman Ali). The system forces a password change at first login. Set a strong `SECRET_KEY` before real use.

## Deploy online
1. Create a private GitHub repository and upload the contents of this folder.
2. Create a Render Web Service and connect the repository.
3. Build command: `pip install -r requirements.txt`; start command: `gunicorn app:app`.
4. Configure a persistent PostgreSQL database and set `DATABASE_URL` and a strong `SECRET_KEY` environment variable.
5. Deploy, open the HTTPS URL on mobile Chrome, and use Add to Home Screen if offered.

## Version 4 notes
New modules use the same searchable CRUD screens, CSV export and role-based permissions as existing modules. New database tables are created automatically when the application starts. Existing records are retained. Document file upload is not included yet; the document register stores a file name/reference only. Email/SMS reminders and automated contractor invoice generation are not included.

## Important limitations before production
This is an improved starter version, not an audited enterprise product. It still needs a formal security review, CSRF protection, password reset/change workflow, audit trail, scheduled email/SMS notifications, database restore procedure, organization-specific access permissions and tested automated backups. SQLite backup download is for local SQLite deployments; hosted PostgreSQL backups must be made through the hosting/database provider. Test with sample records before entering official company data.

## Windows local installation (including 64-bit Windows 8)
1. Extract the ZIP to a folder such as `C:\\FleetManagement`.
2. Install Python 3.8 (64-bit) or newer and enable **Add Python to PATH**. For original Windows 8, Python 3.8 is the safer compatibility choice; Windows 8.1 can use newer supported Python versions.
3. Double-click `install_windows.bat` (internet is needed once to install packages).
4. Double-click `start_windows.bat`, then open `http://127.0.0.1:5000`.
5. First login: username `farman`, temporary password `Farman@123`. Change it immediately when prompted.

The Windows setup uses SQLite and does not require PostgreSQL or Gunicorn. The database is stored locally in the app's `instance` folder. Keep the server command window open while using the software. Use the administrator Backup menu regularly. The browser interface loads Bootstrap assets from a CDN, so internet improves the styling; core local data operations are served by the local Flask app.


## V6 additions (all new features)
- Document upload (PDF/photo) on Vehicle Documents; Alerts page with WhatsApp links + daily email digest (optional SMTP/SMS webhook)
- Fuel linked to vehicle (km/litre, cost/km, fuel anomaly flags); Service Schedules (km/day based) with Mark done
- Dispatch rules: blocks expired licence/insurance/fitness, inactive driver/vehicle, and trip clashes
- Complaint SLA + escalation; contractor invoice PDF; partial payments with balance
- Driver payroll (salary, absent deduction, overtime); reports with date filter, Excel and PDF
- Security: password reset (admin + email link), 2FA (authenticator app), Secure cookie on hosted installs, Recycle Bin, audit log with old -> new values
- Restore from backup, daily auto backup, full backup ZIP (DB + uploads), pagination, offline page (service worker)
- Accidents & Challans, Tyres/Batteries/Parts, Branch field, Live Map and Driver mobile page (GPS needs HTTPS)
Tests: `python -m unittest discover -s tests -v`

## Route planner (staff transport)
Routes -> "Stops & Map" button. Add stops in order (first stop = route name, e.g. "Malir 15"), place staff on stops
(bulk lines like `Farman, Malir 15`), and the map locates each stop (OpenStreetMap search) and draws the road route.
Drag a pin or use the pin button to correct a location. Needs internet for the map; locations are saved after the first search.

## Route planner v2
- Seat check: route shows staff/seats, warns (also in Alerts) when staff exceed the vehicle capacity.
- Pickup times: set the factory arrival time, press "Waqt nikalein" - times are worked back from road durations x traffic factor.
- Staff messages: WhatsApp button per staff (and "Tabdeeli ka notice" for changes); bulk SMS only if SMS_WEBHOOK_URL is set.


## Complaint by QR scan
Complaint QR (sidebar) prints a sticker per vehicle. Scanning opens /report (no login): the person enters name, mobile and the problem;
a complaint is created (source "QR Scan", vehicle and route filled in), they see an English confirmation on screen, and an SMS/email
confirmation is sent automatically if SMS_WEBHOOK_URL / SMTP are configured. Office staff get a WhatsApp button on every complaint.
The QR only works for outside phones if the software is hosted online - set PUBLIC_BASE_URL.
