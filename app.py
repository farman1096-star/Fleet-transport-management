import os, io, csv, json, re, time, uuid, base64, hashlib, hmac, struct, shutil, smtplib, secrets, sqlite3, tempfile, threading
import urllib.request, urllib.parse
from collections import defaultdict
from email.message import EmailMessage
from datetime import datetime, date, timedelta
from functools import wraps
from flask import (Flask, render_template, request, redirect, url_for, flash,
                   session, abort, send_file, send_from_directory, jsonify, g)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text, or_, and_
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

app = Flask(__name__)
# Keep a random signing key between restarts for local installations.
os.makedirs(app.instance_path, exist_ok=True)
_secret_path = os.path.join(app.instance_path, "secret.key")
_secret_key = os.getenv("SECRET_KEY")
if not _secret_key:
    if os.path.exists(_secret_path):
        with open(_secret_path, "r", encoding="utf-8") as _sf:
            _secret_key = _sf.read().strip()
    else:
        _secret_key = secrets.token_hex(32)
        with open(_secret_path, "w", encoding="utf-8") as _sf:
            _sf.write(_secret_key)
_db_url = os.getenv("DATABASE_URL", "sqlite:///fleet.db")
if _db_url.startswith("postgres://"):
    _db_url = _db_url.replace("postgres://", "postgresql+psycopg://", 1)
elif _db_url.startswith("postgresql://"):
    _db_url = _db_url.replace("postgresql://", "postgresql+psycopg://", 1)
_secure_cookie = os.getenv("SESSION_COOKIE_SECURE", "1" if os.getenv("DATABASE_URL") else "0") == "1"
app.config.update(
    SECRET_KEY=_secret_key,
    SESSION_COOKIE_SECURE=_secure_cookie,
    MAX_CONTENT_LENGTH=int(os.getenv("MAX_UPLOAD_MB", "12")) * 1024 * 1024,
    SQLALCHEMY_DATABASE_URI=_db_url,
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=10),
)
db = SQLAlchemy(app)

OWNER_NAME = os.getenv("OWNER_NAME", "Farman Ali")
OWNER_USERNAME = os.getenv("OWNER_USERNAME", "farman")
VEHICLE_TYPES = ["Bus", "Hiace", "Coaster", "Car", "Jeep", "Other"]
ACTIONS = ("view", "add", "edit", "delete")
UPLOAD_DIR = os.path.join(app.instance_path, "uploads")
BACKUP_DIR = os.path.join(app.instance_path, "backups")
ALLOWED_UPLOAD = {"pdf", "png", "jpg", "jpeg", "webp", "doc", "docx", "xls", "xlsx"}
PER_PAGE = 25
COMPLAINT_SLA_DAYS = int(os.getenv("COMPLAINT_SLA_DAYS", "3"))
ALERT_DAYS = int(os.getenv("ALERT_DAYS", "30"))
SERVICE_WARN_KM = float(os.getenv("SERVICE_WARN_KM", "500"))
SERVICE_WARN_DAYS = int(os.getenv("SERVICE_WARN_DAYS", "14"))
os.makedirs(UPLOAD_DIR, exist_ok=True)

# ----------------------------------------------------------------- models
class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    full_name = db.Column(db.String(120))
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default="operator")  # admin/manager/operator/viewer/custom
    permissions = db.Column(db.Text)                      # used only when role == custom
    active = db.Column(db.Boolean, default=True)
    is_owner = db.Column(db.Boolean, default=False)
    must_change = db.Column(db.Boolean, default=False)
    last_login = db.Column(db.DateTime)
    failed_count = db.Column(db.Integer, default=0)
    locked_until = db.Column(db.DateTime)
    email = db.Column(db.String(120))
    totp_secret = db.Column(db.String(64))
    totp_enabled = db.Column(db.Boolean, default=False)
    driver_id = db.Column(db.Integer)  # links a login to a Driver record (driver mobile page)

class AuditLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ts = db.Column(db.DateTime, default=datetime.utcnow)
    username = db.Column(db.String(80))
    action = db.Column(db.String(30))
    module = db.Column(db.String(40))
    detail = db.Column(db.String(300))
    ip = db.Column(db.String(60))
    changes = db.Column(db.Text)

class Bus(db.Model):  # table kept as "bus" for backward compatibility; UI says Vehicle
    id = db.Column(db.Integer, primary_key=True)
    registration_no = db.Column(db.String(40), unique=True, nullable=False)
    vehicle_type = db.Column(db.String(30), default="Bus")
    other_type = db.Column(db.String(80))
    make_model = db.Column(db.String(100))
    capacity = db.Column(db.Integer)
    status = db.Column(db.String(30), default="Active")
    assigned_user_id = db.Column(db.String(80))
    insurance_expiry = db.Column(db.Date)
    fitness_expiry = db.Column(db.Date)
    notes = db.Column(db.Text)
    branch = db.Column(db.String(80))
    last_lat = db.Column(db.Float)
    last_lng = db.Column(db.Float)
    last_speed = db.Column(db.Float)
    last_seen = db.Column(db.DateTime)

class Employee(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    employee_code = db.Column(db.String(40), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(40))
    department = db.Column(db.String(100))
    active = db.Column(db.Boolean, default=True)
    branch = db.Column(db.String(80))

class Route(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    route_code = db.Column(db.String(40), unique=True, nullable=False)
    route_name = db.Column(db.String(120), nullable=False)
    pickup_points = db.Column(db.Text)
    drop_points = db.Column(db.Text)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"))
    arrival_time = db.Column(db.String(10))  # time the vehicle must reach the final stop (factory/office)

class RouteStop(db.Model):  # ordered pickup points of a route (staff transport)
    id = db.Column(db.Integer, primary_key=True)
    route_id = db.Column(db.Integer, db.ForeignKey("route.id"), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    seq = db.Column(db.Integer, default=0)
    pickup_time = db.Column(db.String(10))
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)

class RouteMapping(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    employee_id = db.Column(db.Integer, db.ForeignKey("employee.id"), nullable=False)
    route_id = db.Column(db.Integer, db.ForeignKey("route.id"), nullable=False)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"))
    stop_id = db.Column(db.Integer, db.ForeignKey("route_stop.id"))
    effective_date = db.Column(db.Date, default=date.today)

class Attendance(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"), nullable=False)
    entry_date = db.Column(db.Date, default=date.today, nullable=False)
    status = db.Column(db.String(30), default="Present")
    in_time = db.Column(db.String(10))
    out_time = db.Column(db.String(10))
    overtime = db.Column(db.Boolean, default=False)
    overtime_hours = db.Column(db.Float, default=0)
    driver_id = db.Column(db.Integer, db.ForeignKey("driver.id"))
    remarks = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

class VehicleLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"), nullable=False)
    log_date = db.Column(db.Date, default=date.today)
    driver_name = db.Column(db.String(120))
    driver_id = db.Column(db.Integer, db.ForeignKey("driver.id"))
    start_odometer = db.Column(db.Float)
    end_odometer = db.Column(db.Float)
    start_time = db.Column(db.String(10))
    end_time = db.Column(db.String(10))
    purpose = db.Column(db.String(200))
    notes = db.Column(db.Text)

class Maintenance(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    work_order_no = db.Column(db.String(40), unique=True, nullable=False)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"), nullable=False)
    work_type = db.Column(db.String(30), default="Routine")
    description = db.Column(db.Text, nullable=False)
    due_date = db.Column(db.Date)
    service_date = db.Column(db.Date)
    cost = db.Column(db.Float, default=0)
    status = db.Column(db.String(30), default="Pending")
    vendor = db.Column(db.String(120))
    notes = db.Column(db.Text)

class FuelCard(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    card_number = db.Column(db.String(60), unique=True, nullable=False)
    holder_name = db.Column(db.String(120), nullable=False)
    employee_code = db.Column(db.String(40))
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"))
    monthly_limit = db.Column(db.Float, default=0)
    status = db.Column(db.String(30), default="Active")

class Driver(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    driver_code = db.Column(db.String(40), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(40))
    cnic = db.Column(db.String(30))
    licence_no = db.Column(db.String(60))
    licence_expiry = db.Column(db.Date)
    joining_date = db.Column(db.Date)
    salary = db.Column(db.Float, default=0)
    status = db.Column(db.String(30), default="Active")
    notes = db.Column(db.Text)
    branch = db.Column(db.String(80))
    overtime_rate = db.Column(db.Float, default=0)

class Trip(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    trip_no = db.Column(db.String(50), unique=True, nullable=False)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"), nullable=False)
    driver_id = db.Column(db.Integer, db.ForeignKey("driver.id"))
    trip_date = db.Column(db.Date, default=date.today)
    route_id = db.Column(db.Integer, db.ForeignKey("route.id"))
    destination = db.Column(db.String(160))
    start_time = db.Column(db.String(10))
    end_time = db.Column(db.String(10))
    start_odometer = db.Column(db.Float)
    end_odometer = db.Column(db.Float)
    status = db.Column(db.String(30), default="Scheduled")
    remarks = db.Column(db.Text)

class Vendor(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    vendor_name = db.Column(db.String(140), unique=True, nullable=False)
    contact_person = db.Column(db.String(120))
    phone = db.Column(db.String(40))
    email = db.Column(db.String(120))
    service_type = db.Column(db.String(100))
    address = db.Column(db.Text)
    status = db.Column(db.String(30), default="Active")

class Expense(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    expense_no = db.Column(db.String(50), unique=True, nullable=False)
    expense_date = db.Column(db.Date, default=date.today)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"))
    vendor_id = db.Column(db.Integer, db.ForeignKey("vendor.id"))
    category = db.Column(db.String(60), default="Other")
    description = db.Column(db.Text)
    amount = db.Column(db.Float, default=0)
    payment_status = db.Column(db.String(30), default="Unpaid")
    paid_amount = db.Column(db.Float, default=0)
    reference_no = db.Column(db.String(80))
    remarks = db.Column(db.Text)

    @property
    def balance(self):
        return round((self.amount or 0) - (self.paid_amount or 0), 2)

class Complaint(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    complaint_no = db.Column(db.String(50), unique=True, nullable=False)
    complaint_date = db.Column(db.Date, default=date.today)
    employee_id = db.Column(db.Integer, db.ForeignKey("employee.id"))
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"))
    category = db.Column(db.String(60), default="Other")
    details = db.Column(db.Text, nullable=False)
    assigned_to = db.Column(db.String(120))
    status = db.Column(db.String(30), default="Open")
    resolution = db.Column(db.Text)
    closed_date = db.Column(db.Date)
    driver_id = db.Column(db.Integer, db.ForeignKey("driver.id"))
    route_id = db.Column(db.Integer, db.ForeignKey("route.id"))
    contact_name = db.Column(db.String(120))
    contact_phone = db.Column(db.String(40))
    contact_email = db.Column(db.String(120))
    source = db.Column(db.String(20), default="Office")
    confirm_sent = db.Column(db.String(60))

class VehicleDocument(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"), nullable=False)
    document_type = db.Column(db.String(60), nullable=False)
    document_no = db.Column(db.String(80))
    issue_date = db.Column(db.Date)
    expiry_date = db.Column(db.Date)
    file_reference = db.Column(db.String(255))
    file_path = db.Column(db.String(255))
    status = db.Column(db.String(30), default="Valid")
    notes = db.Column(db.Text)

class FuelTransaction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    card_id = db.Column(db.Integer, db.ForeignKey("fuel_card.id"), nullable=False)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"))
    transaction_date = db.Column(db.Date, default=date.today)
    station = db.Column(db.String(120))
    litres = db.Column(db.Float, default=0)
    rate_per_litre = db.Column(db.Float, default=0)
    amount = db.Column(db.Float, default=0)
    odometer = db.Column(db.Float)
    reference_no = db.Column(db.String(80))
    notes = db.Column(db.Text)

class ServiceSchedule(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"), nullable=False)
    task = db.Column(db.String(120), nullable=False)
    interval_km = db.Column(db.Float)
    interval_days = db.Column(db.Integer)
    last_done_date = db.Column(db.Date)
    last_done_km = db.Column(db.Float)
    status = db.Column(db.String(20), default="Active")
    notes = db.Column(db.Text)

class Incident(db.Model):  # accidents, challans (traffic fines), breakdowns
    id = db.Column(db.Integer, primary_key=True)
    ref_no = db.Column(db.String(60), unique=True, nullable=False)
    record_type = db.Column(db.String(30), default="Challan")
    incident_date = db.Column(db.Date, default=date.today)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"))
    driver_id = db.Column(db.Integer, db.ForeignKey("driver.id"))
    location = db.Column(db.String(160))
    description = db.Column(db.Text)
    amount = db.Column(db.Float, default=0)
    paid = db.Column(db.Boolean, default=False)
    claim_no = db.Column(db.String(80))
    status = db.Column(db.String(30), default="Open")

class InventoryItem(db.Model):  # tyres, batteries, spare parts
    id = db.Column(db.Integer, primary_key=True)
    item_code = db.Column(db.String(60), unique=True, nullable=False)
    category = db.Column(db.String(30), default="Tyre")
    name = db.Column(db.String(140), nullable=False)
    serial_no = db.Column(db.String(80))
    quantity = db.Column(db.Float, default=1)
    unit_cost = db.Column(db.Float, default=0)
    bus_id = db.Column(db.Integer, db.ForeignKey("bus.id"))
    fitted_date = db.Column(db.Date)
    fitted_km = db.Column(db.Float)
    expected_life_km = db.Column(db.Float)
    status = db.Column(db.String(30), default="In Stock")
    notes = db.Column(db.Text)

class RecycleBin(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ts = db.Column(db.DateTime, default=datetime.utcnow)
    module = db.Column(db.String(40))
    record_id = db.Column(db.Integer)
    label = db.Column(db.String(200))
    data = db.Column(db.Text)
    deleted_by = db.Column(db.String(80))

# ------------------------------------------------- module registry (drives UI)
def F(name, label, type="text", **kw):
    return dict(name=name, label=label, type=type, **kw)

MODULES = {
    "buses": dict(title="Vehicles", icon="bus-front", model=Bus, cols=[
        "registration_no", "vehicle_type", "make_model", "capacity", "status",
        "assigned_user_id", "insurance_expiry", "fitness_expiry", "branch"], fields=[
        F("registration_no", "Registration No", req=True),
        F("vehicle_type", "Vehicle Type", "select", choices=VEHICLE_TYPES, req=True),
        F("other_type", "Other Type (specify)"),
        F("make_model", "Make / Model"),
        F("capacity", "Seating Capacity", "int", req=True),
        F("status", "Status", "select", choices=["Active", "Under Maintenance", "Inactive"]),
        F("assigned_user_id", "Assigned Driver / Custodian"),
        F("insurance_expiry", "Insurance Expiry", "date"),
        F("fitness_expiry", "Fitness / Route Permit Expiry", "date"),
        F("branch", "Branch / Depot"),
        F("notes", "Notes", "textarea")]),
    "employees": dict(title="Employees", icon="people", model=Employee, fields=[
        F("employee_code", "Employee Code", req=True), F("name", "Name", req=True),
        F("phone", "Phone"), F("department", "Department"), F("branch", "Branch / Depot"), F("active", "Active", "bool")]),
    "routes": dict(title="Routes", icon="signpost-split", model=Route, fields=[
        F("route_code", "Route Code", req=True), F("route_name", "Route Name", req=True),
        F("bus_id", "Assigned Vehicle", "fk", fk="bus"),
        F("pickup_points", "Pickup Points (notes)", "textarea"), F("drop_points", "Drop Points", "textarea")]),
    "mappings": dict(title="Route Mapping", icon="diagram-3", model=RouteMapping, fields=[
        F("employee_id", "Employee", "fk", fk="employee", req=True),
        F("route_id", "Route", "fk", fk="route", req=True),
        F("bus_id", "Vehicle", "fk", fk="bus"),
        F("stop_id", "Pickup Stop", "fk", fk="stop"),
        F("effective_date", "Effective Date", "date", default="today")]),
    "attendance": dict(title="Attendance & Overtime", icon="calendar-check", model=Attendance, fields=[
        F("bus_id", "Vehicle", "fk", fk="bus", req=True),
        F("entry_date", "Date", "date", req=True, default="today"),
        F("status", "Status", "select", choices=["Present", "Absent", "Leave", "Breakdown"]),
        F("in_time", "In Time", "time"), F("out_time", "Out Time", "time"),
        F("overtime", "Overtime", "bool", bdefault=False), F("overtime_hours", "Overtime Hours", "float"),
        F("driver_id", "Driver (used for payroll)", "fk", fk="driver"),
        F("remarks", "Remarks", "textarea")]),
    "logs": dict(title="Vehicle Logbook", icon="journal-text", model=VehicleLog, fields=[
        F("bus_id", "Vehicle", "fk", fk="bus", req=True),
        F("log_date", "Date", "date", default="today"), F("driver_id", "Driver", "fk", fk="driver"),
        F("driver_name", "Other driver (if not in master)"),
        F("start_odometer", "Start Odometer", "float"), F("end_odometer", "End Odometer", "float"),
        F("start_time", "Start Time", "time"), F("end_time", "End Time", "time"),
        F("purpose", "Purpose"), F("notes", "Notes", "textarea")]),
    "maintenance": dict(title="Maintenance", icon="tools", model=Maintenance, fields=[
        F("work_order_no", "Work Order No", req=True),
        F("bus_id", "Vehicle", "fk", fk="bus", req=True),
        F("work_type", "Work Type", "select", choices=["Routine", "Non-Routine"]),
        F("description", "Description", "textarea", req=True),
        F("due_date", "Due Date", "date"), F("service_date", "Service Date", "date"),
        F("cost", "Cost (PKR)", "float"),
        F("status", "Status", "select", choices=["Pending", "In Progress", "Completed"]),
        F("vendor", "Vendor / Workshop"), F("notes", "Notes", "textarea")]),
    "cards": dict(title="Fuel Cards", icon="credit-card-2-front", model=FuelCard, fields=[
        F("card_number", "Card Number", req=True), F("holder_name", "Holder Name", req=True),
        F("employee_code", "Employee Code"), F("bus_id", "Vehicle", "fk", fk="bus"),
        F("monthly_limit", "Monthly Limit (PKR)", "float"),
        F("status", "Status", "select", choices=["Active", "Blocked", "Expired"])]),
    "fuel": dict(title="Fuel Transactions", icon="fuel-pump", model=FuelTransaction, fields=[
        F("card_id", "Fuel Card", "fk", fk="card", req=True),
        F("bus_id", "Vehicle (auto from card if blank)", "fk", fk="bus"),
        F("transaction_date", "Date", "date", default="today"), F("station", "Station"),
        F("litres", "Litres", "float"), F("rate_per_litre", "Rate / Litre", "float"),
        F("amount", "Amount (auto)", "float", auto=True),
        F("odometer", "Odometer", "float"), F("reference_no", "Reference No"),
        F("notes", "Notes", "textarea")]),
    "drivers": dict(title="Driver Management", icon="person-vcard", model=Driver, cols=[
        "driver_code", "name", "phone", "cnic", "licence_no", "licence_expiry", "salary", "branch", "status"], fields=[
        F("driver_code", "Driver Code", req=True), F("name", "Driver Name", req=True),
        F("phone", "Phone"), F("cnic", "CNIC"), F("licence_no", "Driving Licence No"),
        F("licence_expiry", "Licence Expiry", "date"), F("joining_date", "Joining Date", "date"),
        F("salary", "Monthly Salary (PKR)", "float"), F("overtime_rate", "Overtime Rate / Hour (PKR)", "float"),
        F("branch", "Branch / Depot"),
        F("status", "Status", "select", choices=["Active", "Inactive", "On Leave"]), F("notes", "Notes", "textarea")]),
    "trips": dict(title="Trip & Dispatch Management", icon="signpost-split", model=Trip, fields=[
        F("trip_no", "Trip / Duty No", req=True), F("bus_id", "Vehicle", "fk", fk="bus", req=True),
        F("driver_id", "Driver", "fk", fk="driver"), F("trip_date", "Trip Date", "date", default="today"),
        F("route_id", "Route", "fk", fk="route"), F("destination", "Destination"),
        F("start_time", "Start Time", "time"), F("end_time", "End Time", "time"),
        F("start_odometer", "Start KM", "float"), F("end_odometer", "End KM", "float"),
        F("status", "Status", "select", choices=["Scheduled", "Running", "Completed", "Cancelled", "Breakdown"]), F("remarks", "Remarks", "textarea")]),
    "vendors": dict(title="Vendor Management", icon="building", model=Vendor, fields=[
        F("vendor_name", "Vendor / Contractor Name", req=True), F("contact_person", "Contact Person"),
        F("phone", "Phone"), F("email", "Email"), F("service_type", "Service Type"),
        F("address", "Address", "textarea"), F("status", "Status", "select", choices=["Active", "Inactive"])]),
    "expenses": dict(title="Transport Expenses & Billing", icon="cash-coin", model=Expense, fields=[
        F("expense_no", "Bill / Voucher No", req=True), F("expense_date", "Date", "date", default="today"),
        F("bus_id", "Vehicle", "fk", fk="bus"), F("vendor_id", "Vendor", "fk", fk="vendor"),
        F("category", "Expense Category", "select", choices=["Fuel", "Repair", "Maintenance", "Toll", "Parking", "Contractor Bill", "Other"]),
        F("description", "Description", "textarea"), F("amount", "Amount (PKR)", "float"),
        F("paid_amount", "Paid So Far (PKR)", "float"),
        F("balance", "Balance (auto)", "float", auto=True),
        F("payment_status", "Payment Status (auto)", "select", choices=["Unpaid", "Partially Paid", "Paid"]),
        F("reference_no", "Payment Reference"), F("remarks", "Remarks", "textarea")]),
    "complaints": dict(title="Transport Complaints", icon="chat-left-text", model=Complaint,
        cols=["complaint_no", "complaint_date", "contact_name", "contact_phone", "bus_id", "category", "source", "assigned_to", "status"], fields=[
        F("complaint_no", "Complaint No", req=True), F("complaint_date", "Date", "date", default="today"),
        F("employee_id", "Employee", "fk", fk="employee"), F("bus_id", "Vehicle", "fk", fk="bus"),
        F("driver_id", "Driver", "fk", fk="driver"), F("route_id", "Route", "fk", fk="route"),
        F("contact_name", "Complainant Name"), F("contact_phone", "Complainant Phone"), F("contact_email", "Complainant Email"),
        F("source", "Source", "select", choices=["Office", "QR Scan", "Phone", "WhatsApp"]),
        F("category", "Category", "select", choices=["Late Pickup", "Route Issue", "Driver Behaviour", "Vehicle Condition", "Safety", "Other"]),
        F("details", "Complaint Details", "textarea", req=True), F("assigned_to", "Assigned To"),
        F("status", "Status", "select", choices=["Open", "In Progress", "Resolved", "Closed"]),
        F("resolution", "Resolution", "textarea"), F("closed_date", "Closed Date", "date")]),
    "documents": dict(title="Vehicle Documents & Expiry", icon="file-earmark-text", model=VehicleDocument, fields=[
        F("bus_id", "Vehicle", "fk", fk="bus", req=True), F("document_type", "Document Type", "select", choices=["Registration", "Insurance", "Fitness Certificate", "Route Permit", "Tax", "Other"], req=True),
        F("document_no", "Document Number"), F("issue_date", "Issue Date", "date"), F("expiry_date", "Expiry Date", "date"),
        F("file_reference", "File Name / Reference"),
        F("upload", "Upload scan / PDF / photo", "file", store="file_path", name_to="file_reference"),
        F("status", "Status", "select", choices=["Valid", "Expired", "Pending Renewal"]), F("notes", "Notes", "textarea")]),
    "schedules": dict(title="Service Schedules", icon="calendar2-week", model=ServiceSchedule, fields=[
        F("bus_id", "Vehicle", "fk", fk="bus", req=True), F("task", "Service Task (e.g. Oil change)", req=True),
        F("interval_km", "Every (km)", "float"), F("interval_days", "Every (days)", "int"),
        F("last_done_date", "Last Done Date", "date"), F("last_done_km", "Last Done At (km)", "float"),
        F("status", "Status", "select", choices=["Active", "Paused"]), F("notes", "Notes", "textarea")]),
    "incidents": dict(title="Accidents & Challans", icon="exclamation-octagon", model=Incident, fields=[
        F("ref_no", "Reference / Challan No", req=True),
        F("record_type", "Type", "select", choices=["Challan", "Accident", "Breakdown", "Other"]),
        F("incident_date", "Date", "date", default="today"),
        F("bus_id", "Vehicle", "fk", fk="bus"), F("driver_id", "Driver", "fk", fk="driver"),
        F("location", "Location"), F("description", "Description", "textarea"),
        F("amount", "Fine / Damage Cost (PKR)", "float"), F("paid", "Paid / Settled", "bool", bdefault=False),
        F("claim_no", "Insurance Claim No"),
        F("status", "Status", "select", choices=["Open", "Under Review", "Settled", "Closed"])]),
    "inventory": dict(title="Tyres, Batteries & Parts", icon="gear-wide-connected", model=InventoryItem, fields=[
        F("item_code", "Item Code", req=True),
        F("category", "Category", "select", choices=["Tyre", "Battery", "Spare Part", "Lubricant", "Other"]),
        F("name", "Item Name", req=True), F("serial_no", "Serial No"),
        F("quantity", "Quantity", "float"), F("unit_cost", "Unit Cost (PKR)", "float"),
        F("bus_id", "Fitted On Vehicle", "fk", fk="bus"), F("fitted_date", "Fitted Date", "date"),
        F("fitted_km", "Fitted At (km)", "float"), F("expected_life_km", "Expected Life (km)", "float"),
        F("status", "Status", "select", choices=["In Stock", "Fitted", "Scrapped"]), F("notes", "Notes", "textarea")]),
}
for _k, _m in MODULES.items():
    _m["key"] = _k
    _m.setdefault("cols", [f["name"] for f in _m["fields"] if f["type"] not in ("textarea", "file")])

FK_SOURCES = {
    "bus": (Bus, lambda o: f"{o.registration_no} ({o.other_type if o.vehicle_type == 'Other' and o.other_type else o.vehicle_type or '-'})"),
    "employee": (Employee, lambda o: f"{o.employee_code} - {o.name}"),
    "route": (Route, lambda o: f"{o.route_code} - {o.route_name}"),
    "card": (FuelCard, lambda o: f"{o.card_number} - {o.holder_name}"),
    "driver": (Driver, lambda o: f"{o.driver_code} - {o.name}"),
    "vendor": (Vendor, lambda o: o.vendor_name),
    "stop": (RouteStop, lambda o: f"{(db.session.get(Route, o.route_id).route_name if db.session.get(Route, o.route_id) else '-')} - {o.name}"),
}

def fk_options():
    return {k: [(o.id, fn(o)) for o in m.query.order_by(m.id).all()] for k, (m, fn) in FK_SOURCES.items()}

# --------------------------------------------------------------- permissions
OPS_MODULES = ["attendance", "logs", "fuel", "maintenance"]

def preset(role):
    allp = {f"{k}:{a}" for k in MODULES for a in ACTIONS}
    views = {f"{k}:view" for k in MODULES}
    if role == "admin": return allp | {"reports:view"}
    if role == "manager": return allp | {"reports:view"}
    if role == "operator":
        return views | {f"{k}:{a}" for k in OPS_MODULES for a in ("add", "edit")} | {"reports:view"}
    if role == "viewer": return views | {"reports:view"}
    return set()

def perms_of(u):
    if u.role == "custom":
        return set(filter(None, (u.permissions or "").split(",")))
    return preset(u.role)

def can(mod, act="view"):
    u = getattr(g, "user", None)
    if not u: return False
    if u.role == "admin": return True
    return f"{mod}:{act}" in g.perms

def is_admin():
    return bool(getattr(g, "user", None)) and g.user.role == "admin"

def login_required(f):
    @wraps(f)
    def w(*a, **k):
        if not g.user: return redirect(url_for("login"))
        return f(*a, **k)
    return w

def admin_required(f):
    @wraps(f)
    def w(*a, **k):
        if not is_admin():
            flash("Administrator permission required.", "warning")
            return redirect(url_for("dashboard"))
        return f(*a, **k)
    return w

def perm_required(mod, act):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            if not can(mod, act):
                flash("You do not have permission for this action.", "warning")
                return redirect(url_for("dashboard"))
            return f(*a, **k)
        return w
    return deco

def audit(action, module="", detail="", changes=None):
    db.session.add(AuditLog(username=(g.user.username if getattr(g, "user", None) else session.get("username", "-")),
                            action=action, module=module, detail=str(detail)[:300],
                            changes=(str(changes)[:4000] if changes else None),
                            ip=request.headers.get("X-Forwarded-For", request.remote_addr)))
    db.session.commit()

# ------------------------------------------------------------------ helpers
def row_dict(o):
    d = {}
    for c in o.__table__.columns:
        v = getattr(o, c.name)
        d[c.name] = v.isoformat() if isinstance(v, (date, datetime)) else v
    return d

def row_from_dict(model, d):
    kw = {}
    for c in model.__table__.columns:
        if c.name not in d: continue
        v = d[c.name]
        if v is not None:
            try: pt = c.type.python_type
            except NotImplementedError: pt = None
            if pt is datetime: v = datetime.fromisoformat(v)
            elif pt is date: v = date.fromisoformat(v)
        kw[c.name] = v
    return model(**kw)

def diff_text(before, after):
    return "; ".join(f"{k}: {before.get(k)!r} -> {after.get(k)!r}" for k in after if before.get(k) != after.get(k))

def summary_text(d):
    return "; ".join(f"{k}={v!r}" for k, v in d.items() if v not in (None, "") and k != "id")

def to_min(t):
    try:
        h, m = (t or "").split(":")[:2]
        return int(h) * 60 + int(m)
    except Exception:
        return None

def wa_number(phone):
    d = re.sub(r"\D", "", phone or "")
    if not d: return ""
    if d.startswith("00"): return d[2:]
    if d.startswith("0"): return "92" + d[1:]
    return d

def wa_link(phone, text):
    n = wa_number(phone)
    return f"https://wa.me/{n}?text={urllib.parse.quote(text)}" if n else ""

def odo_map():
    out = {}
    for model, col in ((VehicleLog, VehicleLog.end_odometer), (Trip, Trip.end_odometer), (FuelTransaction, FuelTransaction.odometer)):
        for bid, m in db.session.query(model.bus_id, db.func.max(col)).group_by(model.bus_id).all():
            if bid is not None and m is not None: out[bid] = max(out.get(bid, 0), m)
    return out

def schedule_status(sc, odos, today=None):
    today = today or date.today()
    due_km = (sc.last_done_km + sc.interval_km) if (sc.interval_km and sc.last_done_km is not None) else None
    due_date = (sc.last_done_date + timedelta(days=sc.interval_days)) if (sc.interval_days and sc.last_done_date) else None
    odo, state, parts = odos.get(sc.bus_id), "ok", []
    if due_km is not None and odo is not None:
        rem = due_km - odo
        if rem <= 0: state = "overdue"; parts.append(f"overdue by {-rem:,.0f} km")
        elif rem <= SERVICE_WARN_KM:
            if state == "ok": state = "soon"
            parts.append(f"due in {rem:,.0f} km")
    if due_date is not None:
        n = (due_date - today).days
        if n < 0: state = "overdue"; parts.append(f"overdue by {-n} day(s)")
        elif n <= SERVICE_WARN_DAYS:
            if state == "ok": state = "soon"
            parts.append(f"due in {n} day(s)")
    if not parts:
        if due_km is None and due_date is None: parts.append("set last-done km/date")
        else: parts.append("OK" + (f" (next at {due_km:,.0f} km)" if due_km is not None else ""))
    return dict(state=state, text=", ".join(parts), due_km=due_km, due_date=due_date)

def collect_alerts():
    today = date.today(); soon = today + timedelta(days=ALERT_DAYS)
    A = []
    def add(level, kind, text, phone=None, who=None):
        A.append(dict(level=level, kind=kind, text=text, phone=phone, who=who))
    def lvl(d):
        n = (d - today).days
        return ("danger" if n <= 7 else "warning"), (f"expired {-n} day(s) ago" if n < 0 else "expires today" if n == 0 else f"expires in {n} day(s)")
    buses = {b.id: b for b in Bus.query.all()}
    reg = lambda i: buses[i].registration_no if i in buses else "-"
    for b in buses.values():
        for lab, d in (("Insurance", b.insurance_expiry), ("Fitness/Permit", b.fitness_expiry)):
            if d and d <= soon:
                l, t = lvl(d); add(l, "Vehicle document", f"{b.registration_no}: {lab} {t}")
    for doc in VehicleDocument.query.filter(VehicleDocument.expiry_date.isnot(None), VehicleDocument.expiry_date <= soon).all():
        l, t = lvl(doc.expiry_date); add(l, "Vehicle document", f"{reg(doc.bus_id)}: {doc.document_type} {t}")
    for d in Driver.query.filter(Driver.licence_expiry.isnot(None), Driver.licence_expiry <= soon).all():
        if d.status == "Inactive": continue
        l, t = lvl(d.licence_expiry); add(l, "Driver licence", f"{d.name}: licence {t}", d.phone, d.name)
    for m in Maintenance.query.filter(Maintenance.status != "Completed", Maintenance.due_date.isnot(None),
                                      Maintenance.due_date <= today + timedelta(days=7)).all():
        n = (m.due_date - today).days
        add("danger" if n < 0 else "warning", "Maintenance", f"{reg(m.bus_id)} / {m.work_order_no}: " + (f"overdue by {-n} day(s)" if n < 0 else f"due in {n} day(s)"))
    odos = odo_map()
    for sc in ServiceSchedule.query.filter_by(status="Active").all():
        info = schedule_status(sc, odos, today)
        if info["state"] != "ok":
            add("danger" if info["state"] == "overdue" else "warning", "Service due", f"{reg(sc.bus_id)}: {sc.task} - {info['text']}")
    month_start = today.replace(day=1); spend = defaultdict(float)
    for x in FuelTransaction.query.filter(FuelTransaction.transaction_date >= month_start): spend[x.card_id] += x.amount or 0
    for c in FuelCard.query.all():
        if c.monthly_limit and spend[c.id] >= 0.9 * c.monthly_limit:
            add("danger" if spend[c.id] >= c.monthly_limit else "warning", "Fuel card",
                f"{c.card_number} ({c.holder_name}): {spend[c.id]:,.0f} of {c.monthly_limit:,.0f} PKR used this month")
    for c in Complaint.query.filter(Complaint.status.in_(["Open", "In Progress"])).all():
        age = (today - c.complaint_date).days if c.complaint_date else 0
        if age > COMPLAINT_SLA_DAYS:
            esc = age > 2 * COMPLAINT_SLA_DAYS
            add("danger" if esc else "warning", "Complaint SLA", f"{c.complaint_no} ({c.category}) open {age} day(s), SLA {COMPLAINT_SLA_DAYS}" + (" - ESCALATE" if esc else ""), None, c.assigned_to)
    for e in Expense.query.filter(Expense.payment_status != "Paid").all():
        if e.balance > 0 and e.expense_date and (today - e.expense_date).days > 30:
            add("warning", "Payable", f"{e.expense_no}: PKR {e.balance:,.0f} unpaid for {(today - e.expense_date).days} days")
    for i in Incident.query.filter(Incident.paid.is_(False), Incident.record_type == "Challan").all():
        if (i.amount or 0) > 0: add("warning", "Challan", f"{i.ref_no} ({reg(i.bus_id)}): fine PKR {i.amount:,.0f} unpaid")
    counts = dict(db.session.query(RouteMapping.route_id, db.func.count(RouteMapping.id)).group_by(RouteMapping.route_id).all())
    for r in Route.query.filter(Route.bus_id.isnot(None)).all():
        b = buses.get(r.bus_id); n = counts.get(r.id, 0)
        if b and b.capacity and n > b.capacity:
            add("danger", "Route capacity", f"{r.route_name}: {n} staff but {b.registration_no} has only {b.capacity} seats")
    A.sort(key=lambda a: 0 if a["level"] == "danger" else 1)
    return A

_ac = {"t": 0.0, "n": 0}
def alerts_count():
    if not getattr(g, "user", None): return 0
    if time.time() - _ac["t"] > 60:
        try: _ac["n"] = len(collect_alerts())
        except Exception: db.session.rollback(); _ac["n"] = 0
        _ac["t"] = time.time()
    return _ac["n"]

def smtp_ready(): return bool(os.getenv("SMTP_HOST"))

def send_email(to, subject, body):
    host = os.getenv("SMTP_HOST")
    if not host: return False, "Email is not configured (set SMTP_HOST, SMTP_USER, SMTP_PASSWORD in the .env file)."
    to = [t for t in (to if isinstance(to, (list, tuple)) else [to]) if t]
    if not to: return False, "No recipient email address. Add an email to the administrator user or set ALERT_EMAILS."
    try:
        msg = EmailMessage(); msg["Subject"] = subject
        msg["From"] = os.getenv("SMTP_FROM") or os.getenv("SMTP_USER") or "fleet@localhost"
        msg["To"] = ", ".join(to); msg.set_content(body)
        port = int(os.getenv("SMTP_PORT", "587"))
        if os.getenv("SMTP_SSL") == "1": srv = smtplib.SMTP_SSL(host, port, timeout=20)
        else:
            srv = smtplib.SMTP(host, port, timeout=20)
            if os.getenv("SMTP_TLS", "1") == "1": srv.starttls()
        if os.getenv("SMTP_USER"): srv.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
        srv.send_message(msg); srv.quit()
        return True, "Email sent."
    except Exception as e:
        return False, f"Email failed: {e}"

def send_sms(numbers, text):
    url = os.getenv("SMS_WEBHOOK_URL")
    if not url: return False, "SMS gateway is not configured (set SMS_WEBHOOK_URL)."
    try:
        hdr = {"Content-Type": "application/json"}
        if os.getenv("SMS_WEBHOOK_TOKEN"): hdr["Authorization"] = "Bearer " + os.getenv("SMS_WEBHOOK_TOKEN")
        for n in numbers:
            urllib.request.urlopen(urllib.request.Request(url, data=json.dumps({"to": n, "message": text}).encode(), headers=hdr), timeout=15).read()
        return True, "SMS sent."
    except Exception as e:
        return False, f"SMS failed: {e}"

def digest_text(alerts):
    lines = [f"Fleet alerts - {date.today():%d-%b-%Y}", f"{len(alerts)} item(s) need attention", ""]
    lines += [f"[{a['level'].upper()}] {a['kind']}: {a['text']}" for a in alerts]
    return "\n".join(lines)

def alert_recipients():
    env = [x.strip() for x in os.getenv("ALERT_EMAILS", "").split(",") if x.strip()]
    return env or [u.email for u in User.query.filter_by(active=True, role="admin") if u.email]

def send_digest(manual=False):
    al = collect_alerts()
    if not al and not manual: return True, "No alerts today."
    ok, msg = send_email(alert_recipients(), f"Fleet alerts ({len(al)})", digest_text(al) if al else "No open alerts.")
    sms = [x.strip() for x in os.getenv("ALERT_SMS_TO", "").split(",") if x.strip()]
    if sms and al: send_sms(sms, f"Fleet: {len(al)} alert(s) need attention. Please check your email or the app.")
    return ok, msg

def sqlite_path():
    if not app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"): return None
    path = db.engine.url.database
    if not os.path.isabs(path): path = os.path.join(app.instance_path, path)
    return path

def auto_backup(prefix="auto"):
    path = sqlite_path()
    if not path or not os.path.exists(path): return None
    os.makedirs(BACKUP_DIR, exist_ok=True)
    dest = os.path.join(BACKUP_DIR, f"fleet_{prefix}_{datetime.now():%Y%m%d_%H%M%S}.db")
    src, dst = sqlite3.connect(path), sqlite3.connect(dest)
    try: src.backup(dst)
    finally: src.close(); dst.close()
    files = sorted(f for f in os.listdir(BACKUP_DIR) if f.startswith("fleet_auto_"))
    for old in files[:-int(os.getenv("BACKUP_KEEP", "14"))]:
        try: os.remove(os.path.join(BACKUP_DIR, old))
        except OSError: pass
    return dest

def daily_job():
    with app.app_context():
        mark = os.path.join(app.instance_path, "last_daily.txt"); today = date.today().isoformat()
        if os.path.exists(mark) and open(mark).read().strip() == today: return
        with open(mark, "w") as fh: fh.write(today)
        try: auto_backup()
        except Exception as e: print("auto backup failed:", e)
        try: send_digest()
        except Exception as e: print("daily digest failed:", e)

def _background_loop():
    time.sleep(20)
    while True:
        try: daily_job()
        except Exception as e: print("daily job error:", e)
        time.sleep(3600)

def start_background():
    if os.getenv("DISABLE_BACKGROUND") != "1":
        threading.Thread(target=_background_loop, daemon=True).start()

# ------------------------------------------------------- two-factor (TOTP, RFC 6238)
def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(10)).decode().rstrip("=")

def totp_now(secret, t=None, step=30, digits=6):
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    counter = int((time.time() if t is None else t) // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return str((struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** digits)).zfill(digits)

def totp_verify(secret, code):
    code = (code or "").strip().replace(" ", "")
    return bool(secret) and any(hmac.compare_digest(totp_now(secret, time.time() + d * 30), code) for d in (-1, 0, 1))

# ------------------------------------------------------------- request hooks
@app.before_request
def load_user():
    g.user, g.perms = None, set()
    uid = session.get("user_id")
    if uid:
        u = db.session.get(User, uid)
        if u and u.active:
            g.user, g.perms = u, perms_of(u)
        else:
            session.clear()
    if request.method == "POST":
        tok = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        if not tok or tok != session.get("csrf"):
            abort(400, "Invalid or missing CSRF token. Reload the page and try again.")
    if g.user and g.user.must_change and request.endpoint not in (
            "account", "account_2fa_setup", "account_2fa_enable", "account_2fa_disable", "logout", "static", "service_worker", "offline"):
        flash("Please change your temporary password to continue.", "warning")
        return redirect(url_for("account"))

def asset(name, cdn):
    """Use the local copy in static/vendor when present (offline), else the CDN."""
    if os.path.exists(os.path.join(app.static_folder, "vendor", name)):
        return url_for("static", filename="vendor/" + name)
    return cdn

@app.context_processor
def inject():
    if "csrf" not in session: session["csrf"] = secrets.token_hex(16)
    return dict(csrf_token=session["csrf"], can=can, is_admin=is_admin, user=g.user, alerts_count=alerts_count, asset=asset,
                modules=MODULES, owner_name=OWNER_NAME, today=date.today())

@app.after_request
def headers(r):
    r.headers["X-Frame-Options"] = "SAMEORIGIN"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    if app.config.get("SESSION_COOKIE_SECURE"): r.headers["Strict-Transport-Security"] = "max-age=31536000"
    return r

# --------------------------------------------------------------------- auth
def finish_login(u):
    u.failed_count, u.locked_until, u.last_login = 0, None, datetime.utcnow()
    db.session.commit()
    session.clear(); session.permanent = True
    session.update(user_id=u.id, username=u.username, csrf=secrets.token_hex(16))
    g.user = u
    audit("login", "auth", u.username)
    return redirect(url_for("dashboard"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        uname = request.form.get("username", "").strip()
        u = User.query.filter(db.func.lower(User.username) == uname.lower()).first()
        now = datetime.utcnow()
        if u and u.locked_until and u.locked_until > now:
            flash("Account temporarily locked after repeated failures. Try again in a few minutes.", "danger")
        elif u and u.active and check_password_hash(u.password_hash, request.form.get("password", "")):
            if u.totp_enabled and u.totp_secret:
                session.clear(); session.update(pending_2fa=u.id, tries=0, csrf=secrets.token_hex(16))
                return redirect(url_for("login_2fa"))
            return finish_login(u)
        else:
            if u:
                u.failed_count = (u.failed_count or 0) + 1
                if u.failed_count >= 5:
                    u.locked_until, u.failed_count = now + timedelta(minutes=10), 0
                db.session.commit()
            flash("Invalid username or password.", "danger")
    return render_template("login.html", smtp_ready=smtp_ready())

@app.route("/login/2fa", methods=["GET", "POST"])
def login_2fa():
    uid = session.get("pending_2fa")
    u = db.session.get(User, uid) if uid else None
    if not u or not u.active or not u.totp_enabled:
        session.clear(); return redirect(url_for("login"))
    if request.method == "POST":
        session["tries"] = session.get("tries", 0) + 1
        if session["tries"] > 5:
            session.clear(); flash("Too many wrong codes. Please sign in again.", "danger"); return redirect(url_for("login"))
        if totp_verify(u.totp_secret, request.form.get("code", "")): return finish_login(u)
        flash("Wrong or expired code.", "danger")
    return render_template("login_2fa.html")

def reset_serializer():
    return URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="pw-reset")

@app.route("/forgot", methods=["GET", "POST"])
def forgot():
    if request.method == "POST":
        ident = request.form.get("identity", "").strip().lower()
        if ident:
            u = User.query.filter(or_(db.func.lower(User.username) == ident, db.func.lower(User.email) == ident)).first()
            if u and u.active and u.email and smtp_ready():
                token = reset_serializer().dumps({"u": u.id, "h": u.password_hash[-16:]})
                link = url_for("reset_password", token=token, _external=True)
                send_email(u.email, "Fleet password reset",
                           f"Hello {u.full_name or u.username},\n\nUse this link within 1 hour to set a new password:\n{link}\n\nIf you did not ask for this, ignore this email.")
                audit("password_reset_request", "auth", u.username)
        flash("If the account has an email address and email is configured, a reset link has been sent. Otherwise ask the administrator to reset your password.", "info")
        return redirect(url_for("login"))
    return render_template("forgot.html")

@app.route("/reset/<token>", methods=["GET", "POST"])
def reset_password(token):
    bad = "This reset link is invalid or has expired."
    try: data = reset_serializer().loads(token, max_age=3600)
    except (BadSignature, SignatureExpired):
        flash(bad, "danger"); return redirect(url_for("login"))
    u = db.session.get(User, data.get("u"))
    if not u or not u.active or u.password_hash[-16:] != data.get("h"):
        flash(bad, "danger"); return redirect(url_for("login"))
    if request.method == "POST":
        new, new2 = request.form.get("new", ""), request.form.get("confirm", "")
        if len(new) < 8: flash("Password must be at least 8 characters.", "danger")
        elif new != new2: flash("Passwords do not match.", "danger")
        else:
            u.password_hash = generate_password_hash(new); u.must_change = False; u.failed_count = 0; u.locked_until = None
            db.session.commit(); audit("password_reset", "auth", u.username)
            flash("Password updated. Please sign in.", "success"); return redirect(url_for("login"))
    return render_template("reset.html")

@app.route("/logout")
def logout():
    if g.user: audit("logout", "auth", g.user.username)
    session.clear()
    return redirect(url_for("login"))

@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    if request.method == "POST":
        cur, new, new2 = (request.form.get(k, "") for k in ("current", "new", "confirm"))
        if not check_password_hash(g.user.password_hash, cur): flash("Current password is wrong.", "danger")
        elif len(new) < 8: flash("New password must be at least 8 characters.", "danger")
        elif new != new2: flash("New passwords do not match.", "danger")
        else:
            g.user.password_hash = generate_password_hash(new); g.user.must_change = False
            db.session.commit(); audit("password_change", "auth", g.user.username)
            flash("Password changed successfully.", "success")
            return redirect(url_for("dashboard"))
    sec = session.get("totp_new")
    uri = f"otpauth://totp/FleetCommand:{g.user.username}?secret={sec}&issuer=FleetCommand" if sec else ""
    return render_template("account.html", totp_new=sec, otpauth=uri)

@app.route("/account/2fa/setup", methods=["POST"])
@login_required
def account_2fa_setup():
    session["totp_new"] = new_totp_secret()
    return redirect(url_for("account"))

@app.route("/account/2fa/enable", methods=["POST"])
@login_required
def account_2fa_enable():
    sec = session.get("totp_new")
    if sec and totp_verify(sec, request.form.get("code", "")):
        g.user.totp_secret, g.user.totp_enabled = sec, True
        db.session.commit(); session.pop("totp_new", None); audit("2fa_enable", "auth", g.user.username)
        flash("Two-factor authentication is now ON.", "success")
    else:
        flash("That code did not match. Check your authenticator app and try again.", "danger")
    return redirect(url_for("account"))

@app.route("/account/2fa/disable", methods=["POST"])
@login_required
def account_2fa_disable():
    if check_password_hash(g.user.password_hash, request.form.get("password", "")):
        g.user.totp_enabled, g.user.totp_secret = False, None
        db.session.commit(); audit("2fa_disable", "auth", g.user.username); flash("Two-factor authentication turned off.", "success")
    else:
        flash("Wrong password.", "danger")
    return redirect(url_for("account"))

# ---------------------------------------------------------------- dashboard
def vtype_label(b):
    return b.other_type if b.vehicle_type == "Other" and b.other_type else (b.vehicle_type or "Unspecified")

@app.route("/")
@login_required
def dashboard():
    if g.user.role == "driver": return redirect(url_for("driver_home"))
    today = date.today(); soon = today + timedelta(days=30)
    buses = Bus.query.all()
    by_type, seats = defaultdict(int), defaultdict(int)
    for b in buses:
        by_type[b.vehicle_type or "Unspecified"] += 1
        seats[b.vehicle_type or "Unspecified"] += b.capacity or 0
    month_start = today.replace(day=1)
    fuel_month = sum(x.amount or 0 for x in FuelTransaction.query.filter(FuelTransaction.transaction_date >= month_start))
    six = (today.replace(day=1) - timedelta(days=150)).replace(day=1)
    trend = defaultdict(float)
    for x in FuelTransaction.query.filter(FuelTransaction.transaction_date >= six):
        trend[x.transaction_date.strftime("%Y-%m")] += x.amount or 0
    months = sorted(trend)[-6:]
    open_m = Maintenance.query.filter(Maintenance.status != "Completed").all()
    mstat = defaultdict(int)
    for m in Maintenance.query.all(): mstat[m.status or "Pending"] += 1
    due = sorted([m for m in open_m if m.due_date and m.due_date <= today], key=lambda m: m.due_date)
    labels = {b.id: b.registration_no for b in buses}
    expiring = []
    for b in buses:
        for lab, d in (("Insurance", b.insurance_expiry), ("Fitness/Permit", b.fitness_expiry)):
            if d and d <= soon: expiring.append((b.registration_no, lab, d, (d - today).days))
    expiring.sort(key=lambda x: x[3])
    recent = AuditLog.query.order_by(AuditLog.id.desc()).limit(8).all() if is_admin() else []
    expense_month = sum(x.amount or 0 for x in Expense.query.filter(Expense.expense_date >= month_start))
    trips_today = Trip.query.filter_by(trip_date=today).count()
    complaints_open = Complaint.query.filter(Complaint.status.in_(["Open", "In Progress"])).count()
    driver_soon = [(d.name, d.licence_expiry, (d.licence_expiry - today).days) for d in Driver.query.all()
                   if d.licence_expiry and d.licence_expiry <= soon]
    driver_soon.sort(key=lambda x: x[2])
    odos = odo_map()
    service_due = sum(1 for sc in ServiceSchedule.query.filter_by(status="Active").all() if schedule_status(sc, odos, today)["state"] != "ok")
    payables = sum(e.balance for e in Expense.query.filter(Expense.payment_status != "Paid").all() if e.balance > 0)
    sla_breach = sum(1 for c in Complaint.query.filter(Complaint.status.in_(["Open", "In Progress"])).all()
                     if c.complaint_date and (today - c.complaint_date).days > COMPLAINT_SLA_DAYS)
    return render_template("dashboard.html", total=len(buses), service_due=service_due, payables=payables, sla_breach=sla_breach,
        active=sum(1 for b in buses if b.status == "Active"), seats_total=sum(seats.values()),
        employees=Employee.query.filter_by(active=True).count(),
        att_today=Attendance.query.filter_by(entry_date=today).count(),
        fuel_month=fuel_month, expense_month=expense_month, trips_today=trips_today,
        complaints_open=complaints_open, driver_soon=driver_soon,
        pending=len(open_m), due=due, labels=labels, expiring=expiring, recent=recent,
        type_labels=list(by_type), type_counts=list(by_type.values()), seat_counts=[seats[k] for k in by_type],
        trend_labels=months, trend_vals=[round(trend[m], 2) for m in months],
        mstat_labels=list(mstat), mstat_vals=list(mstat.values()))

# --------------------------------------------------------- generic module CRUD
def parse(spec, form):
    vals = {}
    for f in spec["fields"]:
        if f.get("auto"): continue
        raw, t = (form.get(f["name"]) or "").strip(), f["type"]
        if t == "file": continue
        if t == "bool": v = f["name"] in form
        elif raw == "":
            if f.get("req"): raise ValueError(f"{f['label']} is required.")
            v = f["choices"][0] if f.get("choices") else None
        elif t in ("int", "fk"): v = int(raw)
        elif t == "float": v = float(raw)
        elif t == "date": v = date.fromisoformat(raw)
        else: v = raw
        vals[f["name"]] = v
    return vals

def check_dispatch(o):
    bus = db.session.get(Bus, o.bus_id) if o.bus_id else None
    day = o.trip_date or date.today()
    if bus:
        if bus.status != "Active": raise ValueError(f"Vehicle {bus.registration_no} is '{bus.status}' and cannot be dispatched.")
        for lab, d in (("insurance", bus.insurance_expiry), ("fitness/permit", bus.fitness_expiry)):
            if d and d < day: raise ValueError(f"Vehicle {bus.registration_no}: {lab} expired on {d:%d-%b-%Y}. Renew before dispatch.")
    drv = db.session.get(Driver, o.driver_id) if o.driver_id else None
    if drv:
        if drv.status != "Active": raise ValueError(f"Driver {drv.name} is '{drv.status}' and cannot be dispatched.")
        if drv.licence_expiry and drv.licence_expiry < day: raise ValueError(f"Driver {drv.name}: licence expired on {drv.licence_expiry:%d-%b-%Y}.")
    conds = [Trip.bus_id == o.bus_id] + ([Trip.driver_id == o.driver_id] if o.driver_id else [])
    others = Trip.query.filter(Trip.trip_date == day, Trip.status.in_(("Scheduled", "Running")),
                               Trip.id != (o.id or 0), or_(*conds)).all()
    a0, a1 = to_min(o.start_time), to_min(o.end_time)
    for t in others:
        b0, b1 = to_min(t.start_time), to_min(t.end_time)
        whole = None in (a0, a1, b0, b1)
        if whole or (a0 < b1 and b0 < a1):
            who = "vehicle" if t.bus_id == o.bus_id else "driver"
            raise ValueError(f"Clash: this {who} is already on trip {t.trip_no} that day"
                             + (" (add start/end times if these are different shifts)." if whole else "."))

def validate(key, o):
    if key == "buses":
        if (o.capacity or 0) <= 0: raise ValueError("Seating capacity must be greater than 0.")
        if o.vehicle_type == "Other" and not o.other_type: raise ValueError("Please specify the vehicle type for 'Other'.")
        if o.vehicle_type != "Other": o.other_type = None
    if key == "logs":
        if o.start_odometer is not None and o.end_odometer is not None and o.end_odometer < o.start_odometer:
            raise ValueError("Ending odometer cannot be less than starting odometer.")
        if o.driver_id and not o.driver_name:
            d = db.session.get(Driver, o.driver_id); o.driver_name = d.name if d else None
    if key == "fuel":
        if (o.litres or 0) < 0: raise ValueError("Fuel litres cannot be negative.")
        card = db.session.get(FuelCard, o.card_id)
        if card:
            if not o.id and card.status != "Active": raise ValueError(f"Fuel card {card.card_number} is {card.status}.")
            if not o.bus_id and card.bus_id: o.bus_id = card.bus_id
        o.amount = round((o.litres or 0) * (o.rate_per_litre or 0), 2)
        if card and card.monthly_limit and o.transaction_date:
            ms = o.transaction_date.replace(day=1); nm = (ms + timedelta(days=32)).replace(day=1)
            used = sum(x.amount or 0 for x in FuelTransaction.query.filter(
                FuelTransaction.card_id == o.card_id, FuelTransaction.transaction_date >= ms,
                FuelTransaction.transaction_date < nm, FuelTransaction.id != (o.id or 0)))
            if used + o.amount > card.monthly_limit:
                flash(f"Warning: card {card.card_number} is now over its monthly limit ({used + o.amount:,.0f} / {card.monthly_limit:,.0f} PKR).", "warning")
    if key == "trips":
        if o.start_odometer is not None and o.end_odometer is not None and o.end_odometer < o.start_odometer:
            raise ValueError("Trip ending KM cannot be less than starting KM.")
        if o.status == "Scheduled" or (o.status == "Running" and not o.id): check_dispatch(o)
    if key == "expenses":
        if (o.amount or 0) < 0: raise ValueError("Expense amount cannot be negative.")
        amt, paid = o.amount or 0, o.paid_amount or 0
        if paid < 0: raise ValueError("Paid amount cannot be negative.")
        if o.payment_status == "Paid" and paid == 0: paid = amt
        if paid > amt: raise ValueError("Paid amount cannot exceed the bill amount.")
        o.paid_amount = paid
        o.payment_status = "Unpaid" if paid <= 0 else ("Paid" if paid >= amt else "Partially Paid")
    if key == "complaints" and o.status in ("Resolved", "Closed") and not o.closed_date:
        o.closed_date = date.today()
    if key == "incidents" and (o.amount or 0) < 0: raise ValueError("Amount cannot be negative.")
    if key == "inventory" and (o.quantity or 0) < 0: raise ValueError("Quantity cannot be negative.")

def save_files(spec, o):
    """Save uploaded files for 'file' fields. Returns old files to delete after a successful commit."""
    olds = []
    for f in spec["fields"]:
        if f["type"] != "file": continue
        fs = request.files.get(f["name"])
        if not fs or not fs.filename: continue
        orig = secure_filename(fs.filename)
        ext = orig.rsplit(".", 1)[-1].lower() if "." in orig else ""
        if ext not in ALLOWED_UPLOAD: raise ValueError("File type not allowed. Use: " + ", ".join(sorted(ALLOWED_UPLOAD)))
        name = f"{uuid.uuid4().hex}.{ext}"
        fs.save(os.path.join(UPLOAD_DIR, name))
        if getattr(o, f["store"], None): olds.append(getattr(o, f["store"]))
        setattr(o, f["store"], name)
        if f.get("name_to"): setattr(o, f["name_to"], orig)
    return olds

def drop_files(names):
    for n in names:
        try: os.remove(os.path.join(UPLOAD_DIR, n))
        except OSError: pass

def form_values(spec, obj=None):
    out = {}
    for f in spec["fields"]:
        v = getattr(obj, f["name"], None) if obj else (date.today() if f.get("default") == "today" else None)
        if f["type"] == "bool": out[f["name"]] = bool(v) if obj else f.get("bdefault", True)
        else: out[f["name"]] = "" if v is None else (v.isoformat() if isinstance(v, date) else v)
    return out

def display(f, v, opts):
    if v is None or v == "": return "-"
    if f["type"] == "bool": return "Yes" if v else "No"
    if f["type"] == "fk": return dict(opts[f["fk"]]).get(v, f"#{v}")
    if isinstance(v, date): return v.strftime("%d-%b-%Y")
    if isinstance(v, float): return f"{v:,.2f}".rstrip("0").rstrip(".") if v % 1 else f"{int(v):,}"
    return v

@app.route("/m/<module>", methods=["GET", "POST"])
@login_required
def module_page(module):
    spec = MODULES.get(module) or abort(404)
    if not can(module, "view"): abort(403)
    model, opts = spec["model"], fk_options()
    if request.method == "POST":
        if not can(module, "add"): abort(403)
        try:
            o = model(**parse(spec, request.form)); validate(module, o)
            save_files(spec, o)
            db.session.add(o); db.session.commit()
            audit("create", module, f"id={o.id}", summary_text(row_dict(o))); flash("Record saved successfully.", "success")
        except Exception as e:
            db.session.rollback(); flash(f"Could not save: {e}. Check required fields and unique values.", "danger")
        return redirect(url_for("module_page", module=module))
    q, vt, br = (request.args.get(k, "").strip() for k in ("q", "type", "branch"))
    query = model.query
    if q:
        cols = [getattr(model, f["name"]) for f in spec["fields"] if f["type"] in ("text", "textarea", "select")]
        query = query.filter(or_(*[c.ilike(f"%{q}%") for c in cols]))
    if module == "buses" and vt: query = query.filter(Bus.vehicle_type == vt)
    if br and hasattr(model, "branch"): query = query.filter(model.branch == br)
    total = query.count()
    pages = max((total + PER_PAGE - 1) // PER_PAGE, 1)
    page = min(max(request.args.get("page", 1, type=int), 1), pages)
    objs = query.order_by(model.id.desc()).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
    fmap = {f["name"]: f for f in spec["fields"]}
    rows = [dict(id=o.id, cells=[(c, display(fmap[c], getattr(o, c), opts)) for c in spec["cols"]],
                 file=getattr(o, "file_path", None), state="") for o in objs]
    heads = [fmap[c]["label"] for c in spec["cols"]]
    if module == "schedules":
        odos, today = odo_map(), date.today()
        for r, o in zip(rows, objs):
            info = schedule_status(o, odos, today); r["state"] = info["state"]; r["cells"].append(("next_due", info["text"]))
        heads.append("Next due")
    if module == "complaints":
        for r, o in zip(rows, objs): r["wa"] = wa_link(o.contact_phone, complaint_text(o, o.status in ("Resolved", "Closed")))
    branches = sorted({b for (b,) in db.session.query(model.branch).distinct() if b}) if hasattr(model, "branch") else []
    return render_template("module.html", spec=spec, module=module, rows=rows, q=q, vt=vt, br=br, opts=opts,
                           heads=heads, vals=form_values(spec), types=VEHICLE_TYPES,
                           page=page, pages=pages, total=total, branches=branches)

@app.route("/m/<module>/<int:rid>/edit", methods=["GET", "POST"])
@login_required
def edit_record(module, rid):
    spec = MODULES.get(module) or abort(404)
    if not can(module, "edit"): abort(403)
    obj = db.session.get(spec["model"], rid) or abort(404)
    if request.method == "POST":
        try:
            before = row_dict(obj)
            for k, v in parse(spec, request.form).items(): setattr(obj, k, v)
            validate(module, obj)
            olds = save_files(spec, obj)
            db.session.commit(); drop_files(olds)
            audit("update", module, f"id={rid}", diff_text(before, row_dict(obj)) or "no field changes")
            flash("Record updated.", "success")
            return redirect(url_for("module_page", module=module))
        except Exception as e:
            db.session.rollback(); flash(f"Update failed: {e}", "danger")
    return render_template("edit.html", spec=spec, module=module, rid=rid, vals=form_values(spec, obj), opts=fk_options())

@app.route("/m/<module>/<int:rid>/delete", methods=["POST"])
@login_required
def delete_record(module, rid):
    spec = MODULES.get(module) or abort(404)
    if not can(module, "delete"): abort(403)
    obj = db.session.get(spec["model"], rid)
    if obj:
        try:
            snap = row_dict(obj)
            label = str(getattr(obj, spec["cols"][0], "") or rid)
            db.session.add(RecycleBin(module=module, record_id=rid, label=label[:200], data=json.dumps(snap), deleted_by=g.user.username))
            db.session.delete(obj); db.session.commit()
            audit("delete", module, f"id={rid}", summary_text(snap)); flash("Record moved to the Recycle Bin (administrator can restore it).", "success")
        except Exception:
            db.session.rollback(); flash("Cannot delete: this record is linked to other records.", "danger")
    return redirect(url_for("module_page", module=module))

@app.route("/recycle")
@login_required
@admin_required
def recycle():
    return render_template("recycle.html", rows=RecycleBin.query.order_by(RecycleBin.id.desc()).limit(300).all(), modules=MODULES)

@app.route("/recycle/<int:bid>/restore", methods=["POST"])
@login_required
@admin_required
def recycle_restore(bid):
    b = db.session.get(RecycleBin, bid) or abort(404)
    mod, rid = b.module, b.record_id
    spec = MODULES.get(mod) or abort(404)
    try:
        db.session.add(row_from_dict(spec["model"], json.loads(b.data))); db.session.delete(b); db.session.commit()
        audit("restore", mod, f"id={rid}"); flash("Record restored.", "success")
    except Exception as e:
        db.session.rollback(); flash(f"Could not restore (a record with the same unique value may already exist): {e}", "danger")
    return redirect(url_for("recycle"))

@app.route("/recycle/<int:bid>/purge", methods=["POST"])
@login_required
@admin_required
def recycle_purge(bid):
    b = db.session.get(RecycleBin, bid) or abort(404)
    try:
        fp = json.loads(b.data).get("file_path")
        if fp: drop_files([fp])
    except Exception: pass
    mod, rid = b.module, b.record_id
    db.session.delete(b); db.session.commit(); audit("purge", mod, f"id={rid}"); flash("Permanently deleted.", "success")
    return redirect(url_for("recycle"))

@app.route("/files/<name>")
@login_required
def download_file(name):
    if not re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{2,5}", name): abort(404)
    if not can("documents", "view"): abort(403)
    d = VehicleDocument.query.filter_by(file_path=name).first()
    return send_from_directory(UPLOAD_DIR, name, as_attachment=True, download_name=(d.file_reference if d and d.file_reference else name))

def export_table(spec):
    opts = fk_options(); maps = {k: dict(v) for k, v in opts.items()}; model = spec["model"]
    flds = [f for f in spec["fields"] if f["type"] != "file"]
    rows = []
    for o in model.query.order_by(model.id.desc()).all():
        r = [o.id]
        for f in flds:
            v = getattr(o, f["name"], None)
            if f["type"] == "fk" and v is not None: v = maps[f["fk"]].get(v, v)
            elif f["type"] == "bool": v = "Yes" if v else "No"
            r.append(v)
        rows.append(r)
    return ["ID"] + [f["label"] for f in flds], rows

@app.route("/export/<module>")
@login_required
def export_csv(module):
    spec = MODULES.get(module) or abort(404)
    if not can(module, "view"): abort(403)
    headers, rows = export_table(spec)
    if request.args.get("fmt") == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font
        wb = Workbook(); ws = wb.active; ws.title = spec["title"][:30]
        ws.append(headers)
        for c in ws[1]: c.font = Font(bold=True)
        for r in rows: ws.append(r)
        for i, h in enumerate(headers, 1):
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(max(len(str(h)) + 4, 12), 40)
        ws.freeze_panes = "A2"
        out = io.BytesIO(); wb.save(out); out.seek(0); audit("export", module, "xlsx")
        return send_file(out, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", as_attachment=True, download_name=f"{module}_export.xlsx")
    buf = io.StringIO(); w = csv.writer(buf); w.writerow(headers)
    for r in rows: w.writerow(["" if v is None else v for v in r])
    audit("export", module, "csv")
    return send_file(io.BytesIO(buf.getvalue().encode("utf-8-sig")), mimetype="text/csv", as_attachment=True, download_name=f"{module}_export.csv")

# -------------------------------------------------------------------- users
def collect_perms(form):
    sel = [f"{k}:{a}" for k in MODULES for a in ACTIONS if f"{k}:{a}" in form]
    if "reports:view" in form: sel.append("reports:view")
    return ",".join(sel)

@app.route("/users")
@login_required
@admin_required
def users():
    return render_template("users.html", rows=User.query.order_by(User.id).all(), perms_of=perms_of)

@app.route("/users/new", methods=["GET", "POST"])
@app.route("/users/<int:uid>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def user_form(uid=None):
    u = db.session.get(User, uid) if uid else None
    if uid and not u: abort(404)
    if request.method == "POST":
        f = request.form; username = f.get("username", "").strip(); pw = f.get("password", "")
        role = f.get("role", "operator")
        try:
            if not u:
                if not username: raise ValueError("Username is required.")
                if User.query.filter(db.func.lower(User.username) == username.lower()).first(): raise ValueError("Username already exists.")
                if len(pw) < 8: raise ValueError("Password must be at least 8 characters.")
                u = User(username=username, password_hash=generate_password_hash(pw), must_change=True); db.session.add(u)
            elif pw:
                if len(pw) < 8: raise ValueError("Password must be at least 8 characters.")
                u.password_hash = generate_password_hash(pw); u.must_change = True
            u.full_name = f.get("full_name", "").strip() or u.full_name
            u.email = f.get("email", "").strip() or None
            u.driver_id = int(f["driver_id"]) if f.get("driver_id") else None
            if not u.is_owner:
                u.role = role if role in ("admin", "manager", "operator", "viewer", "driver", "custom") else "operator"
                u.permissions = collect_perms(f) if u.role == "custom" else None
                u.active = "active" in f
            db.session.commit(); audit("user_save", "users", f"{u.username} role={u.role}")
            flash("User saved.", "success"); return redirect(url_for("users"))
        except Exception as e:
            db.session.rollback(); flash(str(e), "danger")
    return render_template("user_form.html", u=u, cur=(perms_of(u) if u else set()), actions=ACTIONS, drivers=fk_options()["driver"])

@app.route("/users/<int:uid>/reset", methods=["POST"])
@login_required
@admin_required
def user_reset_password(uid):
    u = db.session.get(User, uid) or abort(404)
    if u.is_owner and u.id != g.user.id:
        flash("The owner password can only be changed by the owner.", "danger"); return redirect(url_for("users"))
    tmp = secrets.token_urlsafe(9)
    u.password_hash = generate_password_hash(tmp); u.must_change = True; u.failed_count = 0; u.locked_until = None
    db.session.commit(); audit("password_reset_admin", "users", u.username)
    flash(f"Temporary password for {u.username}: {tmp}  (shown once; the user must change it at next login)", "warning")
    return redirect(url_for("users"))

@app.route("/users/<int:uid>/reset2fa", methods=["POST"])
@login_required
@admin_required
def user_reset_2fa(uid):
    u = db.session.get(User, uid) or abort(404)
    u.totp_enabled, u.totp_secret = False, None
    db.session.commit(); audit("2fa_reset_admin", "users", u.username); flash(f"Two-factor login removed for {u.username}.", "success")
    return redirect(url_for("users"))

@app.route("/users/<int:uid>/delete", methods=["POST"])
@login_required
@admin_required
def user_delete(uid):
    u = db.session.get(User, uid) or abort(404)
    if u.is_owner or u.id == g.user.id: flash("This account cannot be deleted.", "danger")
    else:
        db.session.delete(u); db.session.commit(); audit("user_delete", "users", u.username); flash("User deleted.", "success")
    return redirect(url_for("users"))

@app.route("/audit")
@login_required
@admin_required
def audit_page():
    return render_template("audit.html", rows=AuditLog.query.order_by(AuditLog.id.desc()).limit(500).all())

# ------------------------------------------------------------------ reports
def parse_range():
    def d(k):
        try: return date.fromisoformat(request.args.get(k, ""))
        except ValueError: return None
    return d("from"), d("to")

def in_rng(col, a, b):
    return ([col >= a] if a else []) + ([col <= b] if b else [])

def build_reports(a, b):
    today = date.today(); month_start = today.replace(day=1)
    buses = {x.id: x for x in Bus.query.all()}
    drivers = {x.id: x for x in Driver.query.all()}
    cards = {c.id: c for c in FuelCard.query.all()}
    reg = lambda i: buses[i].registration_no if i in buses else "-"
    veh = defaultdict(lambda: dict(log_km=0.0, trip_km=0.0, litres=0.0, fuel=0.0, maint=0.0, other=0.0, ot=0.0, days=0))
    dst = defaultdict(lambda: dict(trips=0, km=0.0, ot=0.0, complaints=0))
    monthly = defaultdict(lambda: [0.0, 0.0]); fills = defaultdict(list)
    fuel = FuelTransaction.query.filter(*in_rng(FuelTransaction.transaction_date, a, b)).all()
    for x in fuel:
        monthly[x.transaction_date.strftime("%Y-%m") if x.transaction_date else "n/a"][0] += x.litres or 0
        monthly[x.transaction_date.strftime("%Y-%m") if x.transaction_date else "n/a"][1] += x.amount or 0
        bid = x.bus_id or (cards[x.card_id].bus_id if x.card_id in cards else None)
        if bid:
            veh[bid]["litres"] += x.litres or 0; veh[bid]["fuel"] += x.amount or 0; fills[bid].append(x)
    for l in VehicleLog.query.filter(*in_rng(VehicleLog.log_date, a, b)):
        if l.start_odometer is not None and l.end_odometer is not None: veh[l.bus_id]["log_km"] += l.end_odometer - l.start_odometer
    trip_count = 0
    for t in Trip.query.filter(*in_rng(Trip.trip_date, a, b)):
        if t.status == "Cancelled": continue
        trip_count += 1
        km = (t.end_odometer - t.start_odometer) if (t.start_odometer is not None and t.end_odometer is not None) else 0
        veh[t.bus_id]["trip_km"] += km
        if t.driver_id: dst[t.driver_id]["trips"] += 1; dst[t.driver_id]["km"] += km
    for at in Attendance.query.filter(*in_rng(Attendance.entry_date, a, b)):
        veh[at.bus_id]["days"] += 1; veh[at.bus_id]["ot"] += at.overtime_hours or 0
        if at.driver_id: dst[at.driver_id]["ot"] += at.overtime_hours or 0
    for m in Maintenance.query.filter(*in_rng(db.func.coalesce(Maintenance.service_date, Maintenance.due_date), a, b)):
        veh[m.bus_id]["maint"] += m.cost or 0
    cat = defaultdict(lambda: [0.0, 0.0]); expense_total = 0.0
    for e in Expense.query.filter(*in_rng(Expense.expense_date, a, b)):
        expense_total += e.amount or 0
        cat[e.category or "Other"][0] += e.amount or 0; cat[e.category or "Other"][1] += e.paid_amount or 0
        if e.bus_id and e.category != "Fuel": veh[e.bus_id]["other"] += e.amount or 0
    vrows = []
    for bid, v in veh.items():
        if bid not in buses: continue
        km = v["log_km"] or v["trip_km"]; total = v["fuel"] + v["maint"] + v["other"]
        vrows.append(dict(reg=reg(bid), type=vtype_label(buses[bid]), km=km, litres=v["litres"], fuel=v["fuel"], maint=v["maint"],
                          other=v["other"], total=total, days=v["days"], ot=v["ot"], flag="",
                          kmpl=(km / v["litres"]) if (km and v["litres"]) else None, cpk=(total / km) if km else None))
    eff = [r["kmpl"] for r in vrows if r["kmpl"]]; avg = sum(eff) / len(eff) if eff else None
    for r in vrows:
        if r["kmpl"] and avg and r["kmpl"] < 0.7 * avg: r["flag"] = "Low km/litre - check fuel use"
        elif r["litres"] and not r["km"]: r["flag"] = "Fuel recorded but no distance"
    vrows.sort(key=lambda r: r["reg"])
    anomalies = []
    for bid, fl in fills.items():
        avgl = sum(x.litres or 0 for x in fl) / len(fl); byday = defaultdict(int)
        for x in fl:
            byday[x.transaction_date] += 1
            if len(fl) >= 4 and (x.litres or 0) > 2 * avgl:
                anomalies.append((reg(bid), x.transaction_date, f"Unusually large fill: {x.litres:,.0f} L (average {avgl:,.0f} L)"))
        for dday, n in byday.items():
            if n > 1: anomalies.append((reg(bid), dday, f"{n} fuel fills on the same day"))
    comp = Complaint.query.filter(*in_rng(Complaint.complaint_date, a, b)).all()
    ccat = defaultdict(lambda: dict(n=0, open=0, days=[], breach=0)); cveh = defaultdict(int)
    for c in comp:
        r = ccat[c.category or "Other"]; r["n"] += 1
        age = ((c.closed_date or today) - c.complaint_date).days if c.complaint_date else 0
        if c.status in ("Resolved", "Closed"): r["days"].append(age)
        else: r["open"] += 1
        if age > COMPLAINT_SLA_DAYS: r["breach"] += 1
        if c.bus_id: cveh[reg(c.bus_id)] += 1
        if c.driver_id: dst[c.driver_id]["complaints"] += 1
    crows = [(k, v["n"], v["open"], (sum(v["days"]) / len(v["days"]) if v["days"] else None), v["breach"]) for k, v in sorted(ccat.items())]
    vendors = {v.id: v.vendor_name for v in Vendor.query.all()}; vout = defaultdict(float)
    for e in Expense.query.filter(Expense.payment_status != "Paid"):
        if e.balance > 0: vout[vendors.get(e.vendor_id, "(no vendor)")] += e.balance
    spend = defaultdict(float)
    for x in FuelTransaction.query.filter(FuelTransaction.transaction_date >= month_start): spend[x.card_id] += x.amount or 0
    return dict(
        monthly=sorted(monthly.items(), reverse=True)[:24], vrows=vrows, anomalies=anomalies, crows=crows,
        cveh=sorted(cveh.items(), key=lambda kv: -kv[1])[:10],
        drows=sorted([(drivers[i].name, v) for i, v in dst.items() if i in drivers]),
        cat=sorted(cat.items()), vout=sorted(vout.items(), key=lambda kv: -kv[1]),
        cards=[(c, spend[c.id]) for c in cards.values()],
        expense_total=expense_total, trip_count=trip_count,
        fuel_total=sum(x.amount or 0 for x in fuel), litres_total=sum(x.litres or 0 for x in fuel))

@app.route("/reports")
@login_required
@perm_required("reports", "view")
def reports():
    a, b = parse_range()
    return render_template("reports.html", R=build_reports(a, b), a=a, b=b, sla=COMPLAINT_SLA_DAYS)

def _n(v, d=0): return "-" if v is None else f"{v:,.{d}f}"

@app.route("/reports/pdf")
@login_required
@perm_required("reports", "view")
def reports_pdf():
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    a, b = parse_range(); R = build_reports(a, b)
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), leftMargin=28, rightMargin=28, topMargin=28, bottomMargin=28)
    st = getSampleStyleSheet(); el = []
    def tbl(head, rows):
        t = Table([head] + (rows or [["No data"] + [""] * (len(head) - 1)]), repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#142844")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                               ("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), .25, colors.grey),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f9")])]))
        return t
    def h(t): el.extend([Spacer(1, 12), Paragraph(t, st["Heading3"])])
    el += [Paragraph("Fleet &amp; Transport Management - Summary Report", st["Title"]),
           Paragraph(f"Period: {a or 'start'} to {b or 'today'} &nbsp;|&nbsp; Generated {datetime.now():%d-%b-%Y %H:%M} by {g.user.full_name or g.user.username}", st["Normal"])]
    h("Overview")
    el.append(tbl(["Vehicles", "Active", "Trips", "Fuel (PKR)", "Litres", "Expenses (PKR)"],
                  [[Bus.query.count(), Bus.query.filter_by(status="Active").count(), R["trip_count"], _n(R["fuel_total"]), _n(R["litres_total"]), _n(R["expense_total"])]]))
    h("Vehicle cost, mileage and fuel efficiency")
    el.append(tbl(["Vehicle", "Type", "Km", "Litres", "Km/L", "Fuel", "Maint.", "Other", "Total", "Cost/Km", "Note"],
                  [[r["reg"], r["type"], _n(r["km"]), _n(r["litres"], 1), _n(r["kmpl"], 1), _n(r["fuel"]), _n(r["maint"]), _n(r["other"]), _n(r["total"]), _n(r["cpk"], 1), r["flag"]] for r in R["vrows"]]))
    h("Driver-wise summary")
    el.append(tbl(["Driver", "Trips", "Trip km", "Overtime hrs", "Complaints"],
                  [[n, v["trips"], _n(v["km"]), _n(v["ot"], 1), v["complaints"]] for n, v in R["drows"]]))
    h("Expenses by category")
    el.append(tbl(["Category", "Billed (PKR)", "Paid (PKR)", "Outstanding (PKR)"], [[k, _n(v[0]), _n(v[1]), _n(v[0] - v[1])] for k, v in R["cat"]]))
    h("Outstanding payables by vendor (all dates)")
    el.append(tbl(["Vendor", "Outstanding (PKR)"], [[k, _n(v)] for k, v in R["vout"]]))
    h(f"Complaints (SLA = {COMPLAINT_SLA_DAYS} days)")
    el.append(tbl(["Category", "Total", "Open", "Avg days to resolve", "Beyond SLA"], [[k, n, o, _n(av, 1), br] for k, n, o, av, br in R["crows"]]))
    if R["anomalies"]:
        h("Fuel anomalies")
        el.append(tbl(["Vehicle", "Date", "Issue"], [[r, d.strftime("%d-%b-%Y") if d else "-", t] for r, d, t in R["anomalies"]]))
    doc.build(el); out.seek(0); audit("export", "reports", "pdf")
    return send_file(out, mimetype="application/pdf", as_attachment=True, download_name="fleet_summary_report.pdf")

@app.route("/reports/xlsx")
@login_required
@perm_required("reports", "view")
def reports_xlsx():
    from openpyxl import Workbook
    from openpyxl.styles import Font
    a, b = parse_range(); R = build_reports(a, b)
    wb = Workbook(); wb.remove(wb.active)
    def sheet(name, head, rows):
        ws = wb.create_sheet(name); ws.append(head)
        for c in ws[1]: c.font = Font(bold=True)
        for r in rows: ws.append(list(r))
        for i in range(1, len(head) + 1): ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = 18
    sheet("Vehicles", ["Vehicle", "Type", "Km", "Litres", "Km per litre", "Fuel cost", "Maintenance", "Other expenses", "Total cost", "Cost per km", "Note"],
          [[r["reg"], r["type"], r["km"], r["litres"], r["kmpl"], r["fuel"], r["maint"], r["other"], r["total"], r["cpk"], r["flag"]] for r in R["vrows"]])
    sheet("Drivers", ["Driver", "Trips", "Trip km", "Overtime hrs", "Complaints"], [[n, v["trips"], v["km"], v["ot"], v["complaints"]] for n, v in R["drows"]])
    sheet("Expenses", ["Category", "Billed", "Paid", "Outstanding"], [[k, v[0], v[1], v[0] - v[1]] for k, v in R["cat"]])
    sheet("Vendor payables", ["Vendor", "Outstanding"], R["vout"])
    sheet("Complaints", ["Category", "Total", "Open", "Avg days to resolve", "Beyond SLA"], R["crows"])
    sheet("Fuel anomalies", ["Vehicle", "Date", "Issue"], R["anomalies"])
    out = io.BytesIO(); wb.save(out); out.seek(0); audit("export", "reports", "xlsx")
    return send_file(out, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", as_attachment=True, download_name="fleet_reports.xlsx")

@app.route("/payroll")
@login_required
@perm_required("drivers", "view")
def payroll():
    month = request.args.get("month") or date.today().strftime("%Y-%m")
    try: ms = date.fromisoformat(month + "-01")
    except ValueError: ms = date.today().replace(day=1); month = ms.strftime("%Y-%m")
    me = (ms + timedelta(days=32)).replace(day=1)
    by = defaultdict(lambda: dict(ot=0.0, absent=0)); tr = defaultdict(lambda: [0, 0.0])
    for x in Attendance.query.filter(Attendance.entry_date >= ms, Attendance.entry_date < me, Attendance.driver_id.isnot(None)):
        by[x.driver_id]["ot"] += x.overtime_hours or 0
        if x.status == "Absent": by[x.driver_id]["absent"] += 1
    for t in Trip.query.filter(Trip.trip_date >= ms, Trip.trip_date < me, Trip.driver_id.isnot(None), Trip.status != "Cancelled"):
        tr[t.driver_id][0] += 1
        if t.start_odometer is not None and t.end_odometer is not None: tr[t.driver_id][1] += t.end_odometer - t.start_odometer
    rows = []
    for d in Driver.query.filter(Driver.status != "Inactive").order_by(Driver.name):
        base = d.salary or 0; ab = by[d.id]["absent"]; ot = by[d.id]["ot"]; rate = d.overtime_rate or 0
        ded = round(base / 30 * ab, 2); otp = round(ot * rate, 2)
        rows.append(dict(code=d.driver_code, name=d.name, base=base, absent=ab, ded=ded, ot=ot, rate=rate, otp=otp,
                         net=round(base - ded + otp, 2), trips=tr[d.id][0], km=tr[d.id][1]))
    tot = {k: sum(r[k] for r in rows) for k in ("base", "ded", "otp", "net")}
    if request.args.get("fmt") == "csv":
        buf = io.StringIO(); w = csv.writer(buf)
        w.writerow(["Code", "Driver", "Base salary", "Absent days", "Deduction", "Overtime hrs", "OT rate", "Overtime pay", "Net pay", "Trips", "Trip km"])
        for r in rows: w.writerow([r["code"], r["name"], r["base"], r["absent"], r["ded"], r["ot"], r["rate"], r["otp"], r["net"], r["trips"], r["km"]])
        audit("export", "payroll", month)
        return send_file(io.BytesIO(buf.getvalue().encode("utf-8-sig")), mimetype="text/csv", as_attachment=True, download_name=f"payroll_{month}.csv")
    return render_template("payroll.html", rows=rows, month=month, tot=tot)

@app.route("/invoice")
@login_required
@perm_required("expenses", "view")
def vendor_invoice():
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    v = db.session.get(Vendor, request.args.get("vendor", type=int) or 0)
    month = request.args.get("month", "")
    try: ms = date.fromisoformat(month + "-01")
    except ValueError: ms = None
    if not v or not ms:
        flash("Select a vendor and a month to generate the invoice.", "warning"); return redirect(url_for("module_page", module="expenses"))
    me = (ms + timedelta(days=32)).replace(day=1)
    ex = Expense.query.filter(Expense.vendor_id == v.id, Expense.expense_date >= ms, Expense.expense_date < me).order_by(Expense.expense_date).all()
    regs = {b.id: b.registration_no for b in Bus.query.all()}
    inv_no = f"INV-{v.id:03d}-{ms:%Y%m}"
    out = io.BytesIO(); doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36)
    st = getSampleStyleSheet(); el = [Paragraph("Transport Contractor Statement &amp; Invoice", st["Title"]),
        Paragraph(f"<b>Invoice No:</b> {inv_no} &nbsp;&nbsp; <b>Period:</b> {ms:%B %Y} &nbsp;&nbsp; <b>Issued:</b> {date.today():%d-%b-%Y}", st["Normal"]), Spacer(1, 6),
        Paragraph(f"<b>Vendor / Contractor:</b> {v.vendor_name}<br/><b>Contact:</b> {v.contact_person or '-'} &nbsp; {v.phone or ''}<br/><b>Service:</b> {v.service_type or '-'}", st["Normal"]), Spacer(1, 10)]
    rows = [["Date", "Bill No", "Vehicle", "Category", "Description", "Amount", "Paid", "Balance"]]
    for e in ex:
        rows.append([e.expense_date.strftime("%d-%b"), e.expense_no, regs.get(e.bus_id, "-"), e.category or "", Paragraph((e.description or "")[:80], st["BodyText"]),
                     _n(e.amount), _n(e.paid_amount), _n(e.balance)])
    ta, tp = sum(e.amount or 0 for e in ex), sum(e.paid_amount or 0 for e in ex)
    rows.append(["", "", "", "", "TOTAL", _n(ta), _n(tp), _n(ta - tp)])
    t = Table(rows, repeatRows=1, colWidths=[42, 62, 62, 66, 130, 56, 50, 56])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#142844")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                           ("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), .25, colors.grey), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                           ("ALIGN", (5, 1), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    el += [t, Spacer(1, 40), Table([["Prepared by", "Checked by", f"Approved by ({OWNER_NAME})"]], colWidths=[170, 170, 170], style=[("LINEABOVE", (0, 0), (-1, 0), .5, colors.black), ("FONTSIZE", (0, 0), (-1, -1), 8)])]
    doc.build(el); out.seek(0); audit("export", "expenses", f"invoice {inv_no}")
    return send_file(out, mimetype="application/pdf", as_attachment=True, download_name=f"{inv_no}.pdf")

# ------------------------------------------------------------------- alerts / map / driver app
@app.route("/alerts")
@login_required
@perm_required("reports", "view")
def alerts_page():
    al = collect_alerts()
    for a in al: a["wa"] = wa_link(a["phone"], f"Reminder from Fleet Office: {a['text']}") if a.get("phone") else ""
    return render_template("alerts.html", alerts=al, smtp=smtp_ready(), sms=bool(os.getenv("SMS_WEBHOOK_URL")), recipients=alert_recipients() if is_admin() else [])

@app.route("/alerts/send", methods=["POST"])
@login_required
@admin_required
def alerts_send():
    ok, msg = send_digest(manual=True)
    audit("alerts_send", "system", msg[:200]); flash(msg, "success" if ok else "danger")
    return redirect(url_for("alerts_page"))

@app.route("/map")
@login_required
@perm_required("buses", "view")
def live_map():
    return render_template("map.html")

@app.route("/api/positions")
@login_required
@perm_required("buses", "view")
def api_positions():
    return jsonify([dict(id=b.id, reg=b.registration_no, type=vtype_label(b), lat=b.last_lat, lng=b.last_lng, speed=b.last_speed,
                         seen=(b.last_seen.isoformat() + "Z") if b.last_seen else None)
                    for b in Bus.query.filter(Bus.last_lat.isnot(None)).all()])

def my_driver():
    u = getattr(g, "user", None)
    return db.session.get(Driver, u.driver_id) if u and u.driver_id else None

def _my_trip(tid):
    d, t = my_driver(), db.session.get(Trip, tid) or abort(404)
    if not d or t.driver_id != d.id: abort(403)
    return t

@app.route("/driver")
@login_required
def driver_home():
    d = my_driver(); trips = []
    if d:
        trips = Trip.query.filter(Trip.driver_id == d.id, Trip.status.in_(("Scheduled", "Running")),
                                  Trip.trip_date >= date.today() - timedelta(days=1)).order_by(Trip.trip_date, Trip.start_time).all()
    return render_template("driver.html", driver=d, trips=trips, buses={b.id: b for b in Bus.query.all()}, routes={r.id: r for r in Route.query.all()})

@app.route("/driver/trip/<int:tid>/start", methods=["POST"])
@login_required
def driver_trip_start(tid):
    t = _my_trip(tid)
    try:
        if t.status != "Scheduled": raise ValueError("This trip is not in Scheduled state.")
        odo = request.form.get("odometer", type=float)
        if odo is not None: t.start_odometer = odo
        t.status = "Running"
        if not t.start_time: t.start_time = datetime.now().strftime("%H:%M")
        check_dispatch(t)
        db.session.commit(); audit("trip_start", "trips", f"id={t.id}")
        flash("Trip started. Keep this page open to share your location.", "success")
    except Exception as e:
        db.session.rollback(); flash(str(e), "danger")
    return redirect(url_for("driver_home"))

@app.route("/driver/trip/<int:tid>/end", methods=["POST"])
@login_required
def driver_trip_end(tid):
    t = _my_trip(tid)
    try:
        if t.status != "Running": raise ValueError("This trip is not running.")
        odo = request.form.get("odometer", type=float)
        if odo is None: raise ValueError("Enter the ending odometer reading.")
        if t.start_odometer is not None and odo < t.start_odometer: raise ValueError("Ending odometer cannot be below the starting reading.")
        t.end_odometer, t.status, t.end_time = odo, "Completed", datetime.now().strftime("%H:%M")
        db.session.commit(); audit("trip_end", "trips", f"id={t.id}"); flash("Trip completed. Thank you.", "success")
    except Exception as e:
        db.session.rollback(); flash(str(e), "danger")
    return redirect(url_for("driver_home"))

@app.route("/api/position", methods=["POST"])
@login_required
def api_position():
    d = my_driver(); data = request.get_json(silent=True) or {}
    t = Trip.query.filter(Trip.driver_id == d.id, Trip.status == "Running").first() if d else None
    if not t: return jsonify(ok=False, error="no running trip"), 400
    try:
        lat, lng = float(data["lat"]), float(data["lng"])
        assert -90 <= lat <= 90 and -180 <= lng <= 180
    except Exception:
        return jsonify(ok=False, error="bad coordinates"), 400
    try: spd = float(data["speed"]) * 3.6 if data.get("speed") is not None else None
    except (TypeError, ValueError): spd = None
    b = db.session.get(Bus, t.bus_id)
    b.last_lat, b.last_lng, b.last_speed, b.last_seen = lat, lng, spd, datetime.utcnow()
    db.session.commit()
    return jsonify(ok=True)

@app.route("/schedules/<int:sid>/done", methods=["POST"])
@login_required
def schedule_done(sid):
    if not can("schedules", "edit"): abort(403)
    sc = db.session.get(ServiceSchedule, sid) or abort(404)
    km = request.form.get("km", type=float)
    sc.last_done_date = date.today()
    sc.last_done_km = km if km is not None else odo_map().get(sc.bus_id)
    db.session.commit(); audit("service_done", "schedules", f"id={sid}", f"last_done_km={sc.last_done_km}")
    flash("Service marked as done. Next due date/km recalculated.", "success")
    return redirect(url_for("module_page", module="schedules"))

# ------------------------------------------------------------------ route planner (stops + staff + map)
def route_stops(rid):
    return RouteStop.query.filter_by(route_id=rid).order_by(RouteStop.seq, RouteStop.id).all()

def renumber_stops(rid):
    for i, st in enumerate(route_stops(rid), 1): st.seq = i

def get_or_create_stop(route, name):
    key = re.sub(r"\s+", " ", name or "").strip()
    if not key: return None
    for st in route_stops(route.id):
        if st.name.lower() == key.lower(): return st
    mx = db.session.query(db.func.max(RouteStop.seq)).filter(RouteStop.route_id == route.id).scalar() or 0
    st = RouteStop(route_id=route.id, name=key, seq=mx + 1)
    db.session.add(st); db.session.flush()
    return st

def next_employee_code():
    n = Employee.query.count() + 1
    while Employee.query.filter_by(employee_code=f"E-{n:04d}").first(): n += 1
    return f"E-{n:04d}"

def split_staff_line(line):
    for sep in (",", " - ", " \u2013 ", ":", "|", "@", "\t"):
        if sep in line:
            a, b = line.split(sep, 1)
            if a.strip() and b.strip(): return a.strip(), b.strip()
    return None

def cap_warning(route):
    bus = db.session.get(Bus, route.bus_id) if route.bus_id else None
    n = RouteMapping.query.filter_by(route_id=route.id).count()
    if bus and bus.capacity and n > bus.capacity:
        return (f"Dhyan: route '{route.route_name}' par {n} staff hain lekin {bus.registration_no} mein sirf {bus.capacity} seats hain "
                f"({n - bus.capacity} zyada). Doosri gari lagayein ya route do hisson mein baant dein.")
    return None

def staff_message(route, stop, emp, bus, change=False):
    head = "TABDEELI: " if change else ""
    t = f" Pickup waqt: {stop.pickup_time}." if stop and stop.pickup_time else ""
    g_ = f" Gari: {bus.registration_no}." if bus else ""
    where = f"Aap ka pickup stop: {stop.name}." if stop else "Aap ka pickup stop abhi tay nahi hua."
    return f"Assalam o Alaikum {emp.name}. {head}{where}{t}{g_} Route: {route.route_name}. Barae mehrbani 5 minute pehle tayyar rahein."

def route_message_rows(route, change=False):
    bus = db.session.get(Bus, route.bus_id) if route.bus_id else None
    stops = {x.id: x for x in route_stops(route.id)}; emps = {e.id: e for e in Employee.query.all()}
    rows = []
    for m in RouteMapping.query.filter_by(route_id=route.id).all():
        e = emps.get(m.employee_id); st = stops.get(m.stop_id)
        if not e: continue
        text = staff_message(route, st, e, bus, change)
        rows.append(dict(mid=m.id, seq=st.seq if st else 999, stop=st.name if st else "-", time=(st.pickup_time if st else "") or "",
                         name=e.name, phone=e.phone or "", text=text, wa=wa_link(e.phone, text)))
    rows.sort(key=lambda r: (r["seq"], r["name"].lower()))
    return rows

def need_route_edit():
    if not can("routes", "edit"): abort(403)

def assign_employee(route, emp, stop):
    m = RouteMapping.query.filter_by(employee_id=emp.id, route_id=route.id).first()
    if m: m.stop_id = stop.id if stop else None
    else: db.session.add(RouteMapping(employee_id=emp.id, route_id=route.id, bus_id=route.bus_id, stop_id=stop.id if stop else None))
    if m and route.bus_id: m.bus_id = route.bus_id

@app.route("/routes/<int:rid>/planner")
@login_required
def route_planner(rid):
    if not can("routes", "view"): abort(403)
    route = db.session.get(Route, rid) or abort(404)
    stops = route_stops(rid)
    maps = RouteMapping.query.filter_by(route_id=rid).all()
    emps = {e.id: e for e in Employee.query.all()}
    wa_by_mid = {r["mid"]: r["wa"] for r in route_message_rows(route)}
    by_stop = defaultdict(list); unplaced = []
    for m in maps:
        e = emps.get(m.employee_id)
        if not e: continue
        row = dict(mid=m.id, eid=e.id, name=e.name, phone=e.phone or "", code=e.employee_code, wa=wa_by_mid.get(m.id, ""))
        (by_stop[m.stop_id] if m.stop_id else unplaced).append(row)
    data = [dict(id=st.id, seq=st.seq, name=st.name, time=st.pickup_time or "", lat=st.lat, lng=st.lng,
                 staff=[r["name"] for r in by_stop[st.id]]) for st in stops]
    return render_template("route_planner.html", route=route, stops=stops, by_stop=by_stop, unplaced=unplaced, data=data,
                           employees=sorted(emps.values(), key=lambda e: e.name.lower()), buses=fk_options()["bus"],
                           total_staff=len(maps), bus=db.session.get(Bus, route.bus_id) if route.bus_id else None,
                           cap=(db.session.get(Bus, route.bus_id).capacity if route.bus_id and db.session.get(Bus, route.bus_id) else None),
                           can_edit=can("routes", "edit"))

@app.route("/routes/<int:rid>/bulk", methods=["POST"])
@login_required
def route_bulk(rid):
    need_route_edit()
    route = db.session.get(Route, rid) or abort(404)
    try:
        n_stops = n_new_stops = n_staff = n_new_emp = 0; bad = []
        before = len(route_stops(rid))
        for line in (request.form.get("stops") or "").splitlines():
            if line.strip(): get_or_create_stop(route, line)
        n_new_stops = len(route_stops(rid)) - before
        for line in (request.form.get("staff") or "").splitlines():
            if not line.strip(): continue
            parts = split_staff_line(line)
            if not parts: bad.append(line.strip()); continue
            ename, sname = parts
            emp = Employee.query.filter(db.func.lower(Employee.name) == ename.lower()).first()
            if not emp:
                emp = Employee(employee_code=next_employee_code(), name=ename, active=True)
                db.session.add(emp); db.session.flush(); n_new_emp += 1
            assign_employee(route, emp, get_or_create_stop(route, sname)); n_staff += 1
        stops = route_stops(rid)
        if request.form.get("auto_name") and stops: route.route_name = stops[0].name
        db.session.commit()
        audit("route_bulk", "routes", f"id={rid}", f"new stops={len(stops) - before}, staff placed={n_staff}, new employees={n_new_emp}")
        w = cap_warning(route)
        if w: flash(w, "warning")
        flash(f"{len(stops) - before} naye stops, {n_staff} staff stop par laga diye, {n_new_emp} naye employee bane." + (f" Samajh nahi aayi: {'; '.join(bad)} (format: Naam, Stop)" if bad else ""), "warning" if bad else "success")
    except Exception as e:
        db.session.rollback(); flash(f"Could not save: {e}", "danger")
    return redirect(url_for("route_planner", rid=rid))

@app.route("/routes/<int:rid>/stops/add", methods=["POST"])
@login_required
def route_stop_add(rid):
    need_route_edit()
    route = db.session.get(Route, rid) or abort(404)
    name = request.form.get("name", "")
    if not name.strip(): flash("Stop ka naam likhein.", "danger")
    else:
        st = get_or_create_stop(route, name)
        if request.form.get("pickup_time"): st.pickup_time = request.form["pickup_time"].strip()[:10]
        if request.form.get("auto_name") and st.seq == 1: route.route_name = st.name
        db.session.commit(); audit("stop_add", "routes", f"route={rid}", st.name)
    return redirect(url_for("route_planner", rid=rid))

@app.route("/routes/<int:rid>/settings", methods=["POST"])
@login_required
def route_settings(rid):
    need_route_edit()
    route = db.session.get(Route, rid) or abort(404)
    if "arrival_time" in request.form:
        route.arrival_time = request.form["arrival_time"].strip()[:10] or None
    if "bus_id" in request.form:
        route.bus_id = int(request.form["bus_id"]) if request.form["bus_id"] else None
        for m in RouteMapping.query.filter_by(route_id=rid): m.bus_id = route.bus_id
    if request.form.get("name_from_first"):
        stops = route_stops(rid)
        if stops: route.route_name = stops[0].name
        else: flash("Pehle koi stop add karein.", "warning")
    db.session.commit(); audit("route_settings", "routes", f"id={rid}", f"name={route.route_name}, bus_id={route.bus_id}, arrival={route.arrival_time}")
    w = cap_warning(route)
    if w: flash(w, "warning")
    return redirect(url_for("route_planner", rid=rid))

@app.route("/routes/<int:rid>/assign", methods=["POST"])
@login_required
def route_assign(rid):
    need_route_edit()
    route = db.session.get(Route, rid) or abort(404)
    emp = db.session.get(Employee, request.form.get("employee_id", type=int) or 0)
    stop = db.session.get(RouteStop, request.form.get("stop_id", type=int) or 0)
    if not emp or (stop and stop.route_id != rid): flash("Employee ya stop galat hai.", "danger")
    else:
        assign_employee(route, emp, stop); db.session.commit(); audit("route_assign", "routes", f"route={rid}", f"{emp.name} -> {stop.name if stop else '-'}")
        w = cap_warning(route)
        if w: flash(w, "warning")
    return redirect(url_for("route_planner", rid=rid))

@app.route("/routes/<int:rid>/unassign/<int:mid>", methods=["POST"])
@login_required
def route_unassign(rid, mid):
    need_route_edit()
    m = db.session.get(RouteMapping, mid)
    if m and m.route_id == rid:
        db.session.delete(m); db.session.commit(); audit("route_unassign", "routes", f"route={rid}", f"mapping={mid}")
    return redirect(url_for("route_planner", rid=rid))

@app.route("/stops/<int:sid>/update", methods=["POST"])
@login_required
def stop_update(sid):
    need_route_edit()
    st = db.session.get(RouteStop, sid) or abort(404)
    name = re.sub(r"\s+", " ", request.form.get("name", "")).strip()
    if name and name != st.name: st.name, st.lat, st.lng = name, None, None  # re-locate on map
    st.pickup_time = (request.form.get("pickup_time") or "").strip()[:10] or None
    db.session.commit(); audit("stop_update", "routes", f"stop={sid}", st.name)
    return redirect(url_for("route_planner", rid=st.route_id))

@app.route("/stops/<int:sid>/move", methods=["POST"])
@login_required
def stop_move(sid):
    need_route_edit()
    st = db.session.get(RouteStop, sid) or abort(404)
    stops = route_stops(st.route_id); i = stops.index(st)
    j = i - 1 if request.form.get("dir") == "up" else i + 1
    if 0 <= j < len(stops):
        stops[i], stops[j] = stops[j], stops[i]
        for n, x in enumerate(stops, 1): x.seq = n
        db.session.commit(); audit("stop_move", "routes", f"stop={sid}", request.form.get("dir", ""))
    return redirect(url_for("route_planner", rid=st.route_id))

@app.route("/stops/<int:sid>/delete", methods=["POST"])
@login_required
def stop_delete(sid):
    need_route_edit()
    st = db.session.get(RouteStop, sid) or abort(404)
    rid, nm = st.route_id, st.name
    RouteMapping.query.filter_by(stop_id=sid).update({"stop_id": None})
    db.session.delete(st); db.session.flush(); renumber_stops(rid)
    db.session.commit(); audit("stop_delete", "routes", f"route={rid}", nm)
    flash(f"Stop '{nm}' hata diya. Is ke staff ab 'Stop nahi laga' list mein hain.", "success")
    return redirect(url_for("route_planner", rid=rid))

@app.route("/stops/<int:sid>/location", methods=["POST"])
@login_required
def stop_location(sid):
    need_route_edit()
    st = db.session.get(RouteStop, sid) or abort(404)
    data = request.get_json(silent=True) or {}
    try:
        lat, lng = float(data["lat"]), float(data["lng"])
        assert -90 <= lat <= 90 and -180 <= lng <= 180
    except Exception:
        return jsonify(ok=False), 400
    st.lat, st.lng = lat, lng; db.session.commit()
    return jsonify(ok=True)

@app.route("/routes/<int:rid>/times", methods=["POST"])
@login_required
def route_times(rid):
    need_route_edit()
    route = db.session.get(Route, rid) or abort(404)
    data = request.get_json(silent=True) or {}
    ok = lambda t: isinstance(t, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t)
    n = 0
    for sid, t in (data.get("times") or {}).items():
        st = db.session.get(RouteStop, int(sid)) if str(sid).isdigit() else None
        if st and st.route_id == rid and ok(t): st.pickup_time = t; n += 1
    if ok(data.get("arrival")): route.arrival_time = data["arrival"]
    db.session.commit(); audit("route_times", "routes", f"route={rid}", f"{n} pickup times set")
    return jsonify(ok=True, updated=n)

@app.route("/routes/<int:rid>/messages")
@login_required
def route_messages(rid):
    if not can("routes", "view"): abort(403)
    route = db.session.get(Route, rid) or abort(404)
    change = request.args.get("type") == "change"
    return render_template("route_messages.html", route=route, rows=route_message_rows(route, change), change=change,
                           sms=bool(os.getenv("SMS_WEBHOOK_URL")), can_edit=can("routes", "edit"))

@app.route("/routes/<int:rid>/sms", methods=["POST"])
@login_required
def route_sms(rid):
    need_route_edit()
    route = db.session.get(Route, rid) or abort(404)
    sent = fail = nophone = 0
    for r in route_message_rows(route, request.form.get("type") == "change"):
        n = wa_number(r["phone"])
        if not n: nophone += 1; continue
        ok, _ = send_sms(["+" + n], r["text"])
        sent += ok; fail += (not ok)
    audit("route_sms", "routes", f"route={rid}", f"sent={sent}, failed={fail}, no phone={nophone}")
    flash(f"SMS: {sent} bhej diye, {fail} fail, {nophone} ka phone nahi." + ("" if os.getenv("SMS_WEBHOOK_URL") else " (SMS gateway set nahi hai - .env mein SMS_WEBHOOK_URL)"), "success" if sent and not fail else "warning")
    return redirect(url_for("route_messages", rid=rid))

# ------------------------------------------------------------------ public complaint (QR scan)
COMPANY = os.getenv("COMPANY_NAME", "Fleet & Transport Management")
COMPLAINT_CATEGORIES = ["Late Pickup", "Route Issue", "Driver Behaviour", "Vehicle Condition", "Safety", "Other"]
_rl = defaultdict(list)

def rate_ok(key, limit=5, window=3600):
    now = time.time(); _rl[key] = [t for t in _rl[key] if now - t < window]
    if len(_rl[key]) >= limit: return False
    _rl[key].append(now); return True

def public_base():
    return (os.getenv("PUBLIC_BASE_URL") or request.url_root).rstrip("/")

def new_complaint_no():
    prefix = f"CMP-{date.today():%Y%m%d}-"
    n = Complaint.query.filter(Complaint.complaint_no.like(prefix + "%")).count() + 1
    while Complaint.query.filter_by(complaint_no=f"{prefix}{n:04d}").first(): n += 1
    return f"{prefix}{n:04d}"

def complaint_text(c, resolved=False):
    name = c.contact_name or "Customer"
    if resolved:
        return (f"Dear {name}, your complaint {c.complaint_no} has been resolved. Thank you for your patience. "
                f"If the problem continues, please contact our office and quote this number. - {COMPANY}")
    return (f"Dear {name}, thank you for contacting us. Your complaint {c.complaint_no} has been received and will be resolved soon. "
            f"Our representative will contact you shortly. - {COMPANY}")

def _notify_complaint(cid):
    with app.app_context():
        try:
            c = db.session.get(Complaint, cid)
            if not c: return
            text, sent = complaint_text(c), []
            if c.contact_email and smtp_ready() and send_email(c.contact_email, f"Complaint {c.complaint_no} received", text)[0]: sent.append("email")
            n = wa_number(c.contact_phone)
            if n and os.getenv("SMS_WEBHOOK_URL") and send_sms(["+" + n], text)[0]: sent.append("SMS")
            c.confirm_sent = ", ".join(sent) or None; db.session.commit()
            if smtp_ready():
                b = db.session.get(Bus, c.bus_id) if c.bus_id else None
                send_email(alert_recipients(), f"New complaint {c.complaint_no}",
                           f"New complaint received by QR scan\n\nNo: {c.complaint_no}\nName: {c.contact_name}\nPhone: {c.contact_phone}\n"
                           f"Vehicle: {b.registration_no if b else '-'}\nCategory: {c.category}\n\n{c.details}")
        except Exception as e:
            print("complaint notification failed:", e)

@app.route("/report", methods=["GET", "POST"])
def public_report():
    bus = db.session.get(Bus, request.values.get("v", type=int) or 0)
    vals = request.form if request.method == "POST" else {}
    if request.method == "POST":
        f = request.form
        ip = (request.headers.get("X-Forwarded-For", request.remote_addr) or "-").split(",")[0].strip()
        if f.get("website"): return redirect(url_for("public_thanks"))  # honeypot: bots fill hidden field
        name = f.get("name", "").strip()[:120]; phone = re.sub(r"[^\d+]", "", f.get("phone", ""))[:20]
        email = f.get("email", "").strip()[:120]; details = f.get("details", "").strip(); code = f.get("employee_code", "").strip()
        errs = []
        if len(name) < 2: errs.append("Please enter your name.")
        if len(re.sub(r"\D", "", phone)) < 10: errs.append("Please enter a valid mobile number so our representative can contact you.")
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email): errs.append("The email address looks incorrect.")
        if len(details) < 10: errs.append("Please describe the problem (at least 10 characters).")
        if len(details) > 1500: errs.append("Please keep the description under 1500 characters.")
        if not errs and not rate_ok(ip): errs.append("Too many complaints from this device. Please try again later or call our office.")
        if errs:
            for e in errs: flash(e, "danger")
            return render_template("public_complaint.html", bus=bus, vals=vals, cats=COMPLAINT_CATEGORIES)
        cat = f.get("category") if f.get("category") in COMPLAINT_CATEGORIES else "Other"
        route = Route.query.filter_by(bus_id=bus.id).first() if bus else None
        emp = Employee.query.filter(db.func.lower(Employee.employee_code) == code.lower()).first() if code else None
        try:
            c = Complaint(complaint_no=new_complaint_no(), complaint_date=date.today(), employee_id=emp.id if emp else None,
                          bus_id=bus.id if bus else None, route_id=route.id if route else None, category=cat, details=details,
                          status="Open", source="QR Scan", contact_name=name, contact_phone=phone, contact_email=email or None)
            db.session.add(c); db.session.commit()
            db.session.add(AuditLog(username="public", action="create", module="complaints", detail=f"{c.complaint_no} via QR scan", ip=ip)); db.session.commit()
        except Exception:
            db.session.rollback(); flash("Sorry, we could not save your complaint. Please try again.", "danger")
            return render_template("public_complaint.html", bus=bus, vals=vals, cats=COMPLAINT_CATEGORIES)
        session["last_complaint"] = dict(no=c.complaint_no, text=complaint_text(c))
        threading.Thread(target=_notify_complaint, args=(c.id,), daemon=True).start()
        return redirect(url_for("public_thanks"))
    return render_template("public_complaint.html", bus=bus, vals=vals, cats=COMPLAINT_CATEGORIES)

@app.route("/report/thanks")
def public_thanks():
    info = session.get("last_complaint")
    if not info: return redirect(url_for("public_report"))
    return render_template("public_thanks.html", info=info)

@app.route("/complaint-qr")
@login_required
def complaint_qr():
    if not can("complaints", "view"): abort(403)
    base = public_base()
    local = re.search(r"//(localhost|127\.|192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)", base) is not None
    items = [dict(label="General (any vehicle)", sub="", url=f"{base}/report")] + [
        dict(label=b.registration_no, sub=vtype_label(b), url=f"{base}/report?v={b.id}") for b in Bus.query.order_by(Bus.registration_no)]
    return render_template("complaint_qr.html", items=items, base=base, local=local, company=COMPANY)

# ------------------------------------------------------------------ PWA
@app.route("/sw.js")
def service_worker():
    r = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
    r.headers["Service-Worker-Allowed"] = "/"; r.headers["Cache-Control"] = "no-cache"
    return r

@app.route("/offline")
def offline():
    return render_template("offline.html")

@app.route("/backup")
@login_required
@admin_required
def backup_database():
    path = sqlite_path()
    if not path:
        flash("For PostgreSQL, use your hosting provider's database backup facility.", "warning")
        return redirect(url_for("dashboard"))
    if not os.path.exists(path): abort(404)
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db"); tmp.close()
    src, dst = sqlite3.connect(path), sqlite3.connect(tmp.name)
    src.backup(dst); src.close(); dst.close()
    stamp = f"{datetime.now():%Y%m%d_%H%M}"
    if request.args.get("full") == "1":
        import zipfile
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(tmp.name, f"fleet_backup_{stamp}.db")
            for f in os.listdir(UPLOAD_DIR): z.write(os.path.join(UPLOAD_DIR, f), f"uploads/{f}")
        out.seek(0); os.remove(tmp.name); audit("backup", "system", "download full zip")
        return send_file(out, mimetype="application/zip", as_attachment=True, download_name=f"fleet_full_backup_{stamp}.zip")
    with open(tmp.name, "rb") as fh: data = io.BytesIO(fh.read())
    os.remove(tmp.name); audit("backup", "system", "download")
    return send_file(data, mimetype="application/x-sqlite3", as_attachment=True, download_name=f"fleet_backup_{stamp}.db")

@app.route("/restore", methods=["GET", "POST"])
@login_required
@admin_required
def restore_database():
    path = sqlite_path()
    backups = sorted(os.listdir(BACKUP_DIR), reverse=True)[:30] if os.path.isdir(BACKUP_DIR) else []
    if request.method == "POST":
        if not path:
            flash("Web restore works for the local SQLite setup. For PostgreSQL use your hosting provider's restore.", "warning")
            return redirect(url_for("restore_database"))
        if request.form.get("confirm", "").strip() != "RESTORE":
            flash("Type RESTORE in the confirmation box to continue.", "danger"); return redirect(url_for("restore_database"))
        fs, chosen, uname = request.files.get("backup"), request.form.get("existing", ""), g.user.username
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db"); tmp.close()
        try:
            if fs and fs.filename: fs.save(tmp.name)
            elif chosen and re.fullmatch(r"fleet_[A-Za-z_]+_\d{8}_\d{6}\.db", chosen) and os.path.exists(os.path.join(BACKUP_DIR, chosen)):
                shutil.copy(os.path.join(BACKUP_DIR, chosen), tmp.name)
            else: raise ValueError("Choose a backup file to upload, or pick one of the automatic backups.")
            with open(tmp.name, "rb") as fh: head = fh.read(16)
            if head != b"SQLite format 3\x00": raise ValueError("This is not a valid SQLite backup file.")
            c = sqlite3.connect(tmp.name)
            try:
                good = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                tabs = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            finally: c.close()
            if not good or not {"user", "bus"} <= tabs: raise ValueError("The file failed the integrity check or is not a Fleet database.")
            auto_backup("pre_restore")
            db.session.remove(); db.engine.dispose()
            shutil.copy(tmp.name, path)
            init_db()
            db.session.add(AuditLog(username=uname, action="restore_db", module="system", detail="database restored", ip=request.remote_addr)); db.session.commit()
            session.clear(); flash("Database restored. Please sign in again. (A safety copy of the previous data is in instance/backups.)", "success")
            return redirect(url_for("login"))
        except Exception as e:
            db.session.rollback(); flash(f"Restore failed: {e}", "danger")
        finally:
            try: os.remove(tmp.name)
            except OSError: pass
        return redirect(url_for("restore_database"))
    return render_template("restore.html", backups=backups, sqlite=bool(path))

@app.errorhandler(403)
def e403(e): return render_template("error.html", code=403, msg="You do not have permission to open this page."), 403
@app.errorhandler(404)
def e404(e): return render_template("error.html", code=404, msg="Page or record not found."), 404
@app.errorhandler(400)
def e400(e): return render_template("error.html", code=400, msg=getattr(e, "description", "Bad request")), 400

# ---------------------------------------------------------------- bootstrap DB
def ensure_columns():
    insp = inspect(db.engine)
    want = {
        "bus": {"vehicle_type": "VARCHAR(30)", "other_type": "VARCHAR(80)", "insurance_expiry": "DATE", "fitness_expiry": "DATE"},
        "user": {"full_name": "VARCHAR(120)", "permissions": "TEXT", "is_owner": "BOOLEAN DEFAULT FALSE",
                 "must_change": "BOOLEAN DEFAULT FALSE", "last_login": "TIMESTAMP",
                 "failed_count": "INTEGER DEFAULT 0", "locked_until": "TIMESTAMP",
                 "email": "VARCHAR(120)", "totp_secret": "VARCHAR(64)", "totp_enabled": "BOOLEAN DEFAULT FALSE", "driver_id": "INTEGER"},
        "audit_log": {"changes": "TEXT"},
        "route": {"bus_id": "INTEGER", "arrival_time": "VARCHAR(10)"},
        "route_mapping": {"stop_id": "INTEGER"},
        "employee": {"branch": "VARCHAR(80)"},
        "driver": {"branch": "VARCHAR(80)", "overtime_rate": "FLOAT DEFAULT 0"},
        "attendance": {"driver_id": "INTEGER"},
        "vehicle_log": {"driver_id": "INTEGER"},
        "fuel_transaction": {"bus_id": "INTEGER"},
        "expense": {"paid_amount": "FLOAT DEFAULT 0"},
        "complaint": {"driver_id": "INTEGER", "route_id": "INTEGER", "contact_name": "VARCHAR(120)", "contact_phone": "VARCHAR(40)", "contact_email": "VARCHAR(120)", "source": "VARCHAR(20)", "confirm_sent": "VARCHAR(60)"},
        "vehicle_document": {"file_path": "VARCHAR(255)"},
    }
    want["bus"].update({"branch": "VARCHAR(80)", "last_lat": "FLOAT", "last_lng": "FLOAT", "last_speed": "FLOAT", "last_seen": "TIMESTAMP"})
    for table, cols in want.items():
        have = {c["name"] for c in insp.get_columns(table)}
        for name, typ in cols.items():
            if name not in have:
                with db.engine.begin() as conn:
                    conn.execute(text(f'ALTER TABLE "{table}" ADD COLUMN {name} {typ}'))

def init_db():
    db.create_all(); ensure_columns()
    Bus.query.filter(Bus.vehicle_type.is_(None)).update({"vehicle_type": "Bus"}); db.session.commit()
    db.session.execute(text("UPDATE expense SET paid_amount = amount WHERE paid_amount IS NULL AND payment_status = 'Paid'"))
    db.session.execute(text("UPDATE expense SET paid_amount = 0 WHERE paid_amount IS NULL"))
    db.session.commit()
    if not User.query.filter_by(is_owner=True).first():
        pw = os.getenv("ADMIN_PASSWORD", "Farman@123")
        o = User.query.filter(db.func.lower(User.username) == OWNER_USERNAME.lower()).first()
        if not o:
            o = User(username=OWNER_USERNAME, password_hash=generate_password_hash(pw), must_change=True); db.session.add(o)
        o.full_name, o.role, o.is_owner, o.active = OWNER_NAME, "admin", True, True
        db.session.commit()

with app.app_context():
    init_db()
start_background()

if __name__ == "__main__":
    app.run(host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", 5000)), debug=os.getenv("FLASK_DEBUG") == "1")
