import time
import numpy as np
import requests

argv: any
is_running: bool
get_device_state: callable

if not argv.deviceName:
	raise ValueError("`deviceName` is required")
channels = [int(c) for c in argv.selectedChannels] if hasattr(argv, "selectedChannels") else [argv.selectedChannel]
if not argv.uploadUrl:
	raise ValueError("`uploadUrl` is required")
if not argv.apiKey:
	raise ValueError("`apiKey` is required")

def main():
	pressure_readings = {ch: [] for ch in channels}
	start = time.time()
	time_interval = argv.timeInterval if hasattr(argv, 'timeInterval') else 60
	last_error = None
	while is_running:
		try:
			pressureState = get_device_state(argv.deviceName)
			for ch in channels:
				pressure = pressureState["channels"][ch]["pressure"]
				if pressure:  # 0 = Sensor nicht "ok"
					pressure_readings[ch].append(pressure)

			if time.time() - start > time_interval:
				sensors = [{
					"id": f'{argv.deviceName}-{ch}',
					"value": float(np.mean(readings)),
					"unit": "mbar",
				} for ch, readings in pressure_readings.items() if readings]
				pressure_readings = {ch: [] for ch in channels}
				start = time.time()

				if sensors:
					with requests.post(argv.uploadUrl, json={'sensors': sensors},
									   headers={'Authorization': f'Bearer {argv.apiKey}'},
									   timeout=10) as response:
						if response.status_code >= 300:
							print(f"Failed to upload data: {response.status_code} {response.text}")
			last_error = None

		except Exception as e:
			# nicht mehr stumm verschlucken, aber jede Fehlermeldung nur einmal ausgeben
			if repr(e) != last_error:
				print(f"PressureUploader: {e!r}")
				last_error = repr(e)
		time.sleep(1)
