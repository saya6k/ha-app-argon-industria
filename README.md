# ha-app-argon-industria

Source repo for the **Argon Industria** Home Assistant app: status pages on the
Argon ONE V5 OLED, and Zigbee/Thread firmware flashing for the Industria Zigbee
module.

- App docs: [argon-industria/DOCS.md](argon-industria/DOCS.md)

## Release flow

1. Merge to `main`: release-drafter updates the draft.
2. Publish the draft: `build.yml` pushes `ghcr.io/saya6k/app-argon-industria:{ver}`.
3. The build dispatches to ha-apps, which opens a version-bump PR.

## Development

```sh
uv venv --python 3.12 .venv
uv pip install -p .venv -r argon-industria/requirements.txt
.venv/bin/python -m unittest discover -s argon-industria/tests -v
```
