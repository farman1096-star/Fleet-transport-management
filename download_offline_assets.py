"""Run once WITH internet:  python download_offline_assets.py
Saves the design/chart/map/QR libraries into static/vendor so the software looks and works the same with NO internet."""
import os, sys, urllib.request
J = "https://cdn.jsdelivr.net/npm/"
FILES = {
    "bootstrap.min.css": J + "bootstrap@5.3.3/dist/css/bootstrap.min.css",
    "bootstrap.bundle.min.js": J + "bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js",
    "bootstrap-icons.min.css": J + "bootstrap-icons@1.11.3/font/bootstrap-icons.min.css",
    "fonts/bootstrap-icons.woff2": J + "bootstrap-icons@1.11.3/font/fonts/bootstrap-icons.woff2",
    "fonts/bootstrap-icons.woff": J + "bootstrap-icons@1.11.3/font/fonts/bootstrap-icons.woff",
    "chart.umd.min.js": J + "chart.js@4.4.1/dist/chart.umd.min.js",
    "leaflet.css": J + "leaflet@1.9.4/dist/leaflet.css",
    "leaflet.js": J + "leaflet@1.9.4/dist/leaflet.js",
    "qrcode.min.js": "https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js",
}
dest = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "vendor")
ok = bad = 0
for name, url in FILES.items():
    path = os.path.join(dest, name)
    if os.path.exists(path) and os.path.getsize(path) > 1000: ok += 1; continue
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read()
        if len(data) < 1000: raise ValueError("file too small")
        open(path, "wb").write(data); ok += 1; print("downloaded", name)
    except Exception as e:
        bad += 1; print("FAILED", name, "-", e)
print(f"Done: {ok} ready, {bad} failed." + ("" if not bad else " Check the internet connection and run this again."))
sys.exit(1 if bad else 0)
