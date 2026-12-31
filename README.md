# ha-app-argon1v5

Source repo for the **Argon ONE V5** Home Assistant app: status pages on the
Argon ONE V5 OLED, Argon Industria UPS monitoring with an embedded NUT server,
and Zigbee/Thread/BLE firmware flashing for the Industria Zigbee module.

- App docs: [argon1v5/DOCS.md](argon1v5/DOCS.md)

## Release flow

1. Merge to `main`: release-drafter updates the draft.
2. Publish the draft: `build.yml` pushes `ghcr.io/saya6k/app-argon1v5:{ver}`.
3. The build dispatches to ha-apps, which opens a version-bump PR.

## Development

```sh
uv venv --python 3.12 .venv
uv pip install -p .venv -r argon1v5/requirements.txt
.venv/bin/python -m unittest discover -s argon1v5/tests -v
```
