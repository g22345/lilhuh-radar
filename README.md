# Lil Huh Radar

Multi-country, multi-platform encrypted performance cockpit (`US` / `ES` / `JP` + `IG` / future `TikTok` & `KR`).

## Security
- All raw metrics live strictly under `data/` (gitignored).
- Only AES-256-GCM encrypted ciphertext (`docs/data.enc.json`, PBKDF2-HMAC-SHA256 200,000 iterations) is published to GitHub Pages.
- Decryption happens entirely client-side via WebCrypto in your browser.
- View your local passcode on Mac mini:
  ```bash
  security find-generic-password -s lilhuh-radar-pass -w
  ```

## Usage
```bash
# Public refresh + encrypt + push
./sync.sh

# Include optional read-only YouTube Studio Viewed%/APV pull via local Ego profiles
./sync.sh --with-studio
```

## Add a New Country or Platform
Edit `channels.json`, flip `status` to `"active"` (or append a new channel object), and run `./sync.sh`.
