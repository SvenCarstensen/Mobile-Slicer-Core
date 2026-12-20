# iPad discovery integration test

Run this test on a Mac with a private IPv4 interface, Xcode, Flutter, and a
new iPad simulator. The test discovers the helper, confirms that the six-digit
codes match, verifies the saved identity in Keychain and slices a 20 mm cube.
It generates G-code in the simulator without connecting to a printer.

From the client checkout, run `python3 scripts/build_store_client.py --test-stage`
and run `flutter pub get` in the resulting `Build/independent-client/app`
directory. Boot a new iPad simulator and note its UUID from
`xcrun simctl list devices booted`.

From the Core checkout, run the launcher with a Python environment containing
the dependencies in `packaging/requirements.txt`.

```sh
python server/tests/run_ipad_discovery.py /path/to/client/Build/independent-client/app \
  IPAD_SIMULATOR_UUID --payload Build/qa-payload
```

The payload is the prepared macOS helper payload containing the engine,
catalog and corresponding source archive. To build the payload during the
test, pass `--engine /path/to/libplate_bambu.dylib --source /path/to/slicer-source.tar.gz`
instead of `--payload`.

The launcher binds the helper to one private interface and accepts connections
from the host Mac. The approval bridge listens on loopback and confirms a
single pending request with the provisioned fingerprint and matching code.
The helper's certificate and paired-device state are created in a temporary
directory and deleted when the test ends. Delete the disposable simulator
after testing.
