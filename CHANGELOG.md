# Changelog

## 0.2.0

Sicherheit nachgerüstet.

- HTTPS mit eigener Zertifizierungsstelle des Containers, nur TLS 1.3, Schlüsselaustausch post-quanten-hybrid
  (X25519MLKEM768, OpenSSL 3.5). Neue Adresse: `https://<IP>:8443`, Port 8000 leitet weiter.
- Scalable-Sitzung, Stand, Plan und Protokoll verschlüsselt (AES-256-GCM); optionale Master-Passphrase.
- Die Scalable CLI läuft abgeschottet (Landlock).
- Installation und Update nur noch aus signierten Releases, mit Prüfung und Rückfall auf die vorherige Version.
- Gehärtete systemd-Dienste, Prüfung des Host-Namens, Fehlversuchs-Sperre je Gerät, Sitzungsablauf,
  Schwärzung im Protokoll, `momentum backup` und `restore`.
- Debian 13 ist jetzt Voraussetzung.

## 0.1.0

Erste Version.
