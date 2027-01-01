# acreetion-phone desktop app — per-user install by default.
#   make install                    -> ~/.local
#   sudo make install PREFIX=/usr   -> system-wide
PREFIX ?= $(HOME)/.local
DESTDIR ?=
BINDIR = $(DESTDIR)$(PREFIX)/bin
APPSDIR = $(DESTDIR)$(PREFIX)/share/applications
ICONDIR = $(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/apps
PKGDIR = $(DESTDIR)$(PREFIX)/share/acreetion-phone/acreetion_phone

.PHONY: install uninstall test

install:
	install -d $(BINDIR) $(PKGDIR) $(APPSDIR) $(ICONDIR)
	install -m 755 acreetion-phone $(BINDIR)/acreetion-phone
	install -m 644 acreetion_phone/*.py acreetion_phone/style.css $(PKGDIR)/
	install -m 644 org.acreetionos.Phone.desktop $(APPSDIR)/org.acreetionos.Phone.desktop
	install -m 644 icons/org.acreetionos.Phone.svg $(ICONDIR)/org.acreetionos.Phone.svg
	-update-desktop-database $(APPSDIR) >/dev/null 2>&1 || true
	-gtk-update-icon-cache -q $(DESTDIR)$(PREFIX)/share/icons/hicolor >/dev/null 2>&1 || true
	@echo "installed: run 'acreetion-phone' (make sure $(PREFIX)/bin is on your PATH)"

uninstall:
	rm -f $(BINDIR)/acreetion-phone
	rm -f $(APPSDIR)/org.acreetionos.Phone.desktop
	rm -f $(ICONDIR)/org.acreetionos.Phone.svg
	rm -rf $(DESTDIR)$(PREFIX)/share/acreetion-phone
	-update-desktop-database $(APPSDIR) >/dev/null 2>&1 || true

test:
	cd .. && python3 -m unittest discover -s tests
