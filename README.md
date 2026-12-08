# vesper-city

**Vesper City** is a pixel-art city that runs on signals. Every building, vehicle and person on its streets has a stable ID, and numbers you send in (a service's load, a queue length, a GPU's temperature) appear as rooftop displays, building activity and street life. One HTML file, no dependencies, no remote assets.

![Vesper City with its district directory open](docs/screenshot.jpg)

It opens with synthetic demo signals so there is something to watch straight away. From there you can:

| Area | Details |
|---|---|
| **Signals** | Project values onto buildings as billboards, bars, halos or sparklines, with warning and critical states |
| **Modules** | **GPU Monitor** reads real NVIDIA telemetry through a small local collector and gives each GPU three buildings |
| **Local AI** | Connect a local [Ollama](https://ollama.com) model to change the city from a prompt, or to write reports on the signals it can see |
| **Agent console** | Observe the city, preview a batch of JSON commands, apply it atomically, undo it |
| **Street life** | Animated people, vehicles, drones and robots that you can also create and steer through commands |
| **Connect** | The same JSON contract from JavaScript, an agent, or your own feed |

## Run it

Download `index.html` and open it in a browser. To host it, turn on GitHub Pages for this repository (Settings → Pages → deploy from the `main` branch). Use a desktop browser; the interface is designed for a wide screen.

For GPU readings, or if your browser blocks a page opened from a file from reaching Ollama, run the collector described next and use the address it prints.

```js
// In the browser console
spatial.observe({ limit: 5 });                       // what is in the city
spatial.schema();                                    // every command, as tool definitions for a model
await spatial.ingest({ id: 'api.latency', label: 'API latency', value: 182, unit: 'ms', status: 'warning' });
await spatial.execute([{ op: 'emitValue', id: 'queue.depth', value: 41 }]);
spatial.undo();
```

Commands are validated before anything changes. An unknown operation or field is refused, and a batch that fails is rolled back.

## GPU Monitor

![The GPU module connected: one GPU's utilization, temperature and memory shown on three buildings](docs/gpu-monitor.jpg)

*The readings in this picture come from a stand-in for `nvidia-smi` used for testing, not from a real card.*

GPU Monitor is the first module in Vesper's **Modules** workspace. It reads real NVIDIA telemetry, plots temperature, utilization and VRAM history, and projects those measurements into three buildings for each GPU.

### Start in three steps

1. Download this repository (Code → Download ZIP) and extract all of it into one folder.
2. Have **Python 3.9+** and an **NVIDIA GPU with a working driver**. Run `nvidia-smi` in a terminal to check. There are no pip or npm packages to install.
3. On **Windows**, double-click `Start-GPU-Monitor.cmd`. On **Linux**, open the folder in a terminal and run `bash start-gpu-monitor.sh`.

The launcher opens **http://127.0.0.1:9165/?module=gpu&connect=1**, selects Modules and connects the collector. Leave the collector window open. If the browser does not open automatically, copy that URL into it. Stop the collector with Ctrl+C. The city will mark its readings offline.

You can also run `py -3 vesper_gpu.py --open` on Windows, or `python3 vesper_gpu.py --open` on Linux. If port 9165 is busy, append `--port 9166`; the launcher opens the matching URL. `--interval 5` changes the default two-second sample interval. These options work with the launchers too.

Opening `index.html` alone still works for the city, demos, sprites and Ollama controls. To get GPU readings, run the collector. The page also includes a **Download vesper_gpu.py** button inside Modules, which gives you the same file as the one in this repository. The collector serves only the city page from its own folder (`index.html`, or `Vesper-City.html` if you have renamed it) and its read-only `/api/gpu` endpoint.

### What the city shows

The first successful connection stops the synthetic scenario and uses three unused buildings in Glassworks for each GPU. Click **Visit GPU block** to go there. Existing external signal targets are preserved. You can restart a synthetic scenario explicitly from the city dock if you want both sources.

| Measurement | City projection | Module panel |
| --- | --- | --- |
| GPU utilization | Compute tower height and activity | Current percent; 5, 15 or 60-minute chart |
| GPU temperature | Thermal tower changes from cyan to amber or red | Current °C, history, adjustable alert thresholds |
| VRAM occupancy | Memory-bank windows follow occupied percent | Used/total MiB, occupancy percent and history |
| Power and fan | Addressable signals in the signal feed | Watts and fan percent when the driver provides them |
| Lost connection or removed GPU | Gray status and inactive buildings | Last known values labeled offline; visible errors and retry status |

The module supports up to eight GPUs, with stable identities derived from their GPU UUID (or PCI bus address). A missing metric stays **Unavailable**, with gaps in its chart and empty cells in CSV. A zero utilization reading is a real idle measurement. It is not used as a substitute for missing data.

Default temperature alerts are 80 °C (warning) and 90 °C (critical). They are configurable application thresholds, **not manufacturer operating limits**. High utilization and full VRAM can reflect normal workloads. This module reports thermal alerts and telemetry availability; it does not diagnose hardware faults, read ECC health, verify a fan mechanically, or test GPU stability. Review the GPU manufacturer's specifications when choosing alerts.

The collector keeps up to **60 minutes in memory**, starting when it launches. Changing chart windows does not invent earlier samples. Export the selected GPU's visible time window to CSV or JSON from Modules. Restarting the collector creates a new session and resets history. Reloading the city retrieves the retained history from a still-running collector. Background-tab suspension can delay the display; sampling continues in the collector.

**Remove GPU projection** disconnects and restores the original city buildings. Undo and snapshot restore stop pending module work; reconnect to resume current readings. Sensor updates do not fill the city-edit undo stack. A saved city snapshot contains the most recent signal values and short signal histories, but the collector's full time-series history is exported separately.

### Local AI reports

1. Connect GPU Monitor and wait for current readings.
2. Click **Ask Local AI**. This sets the report source to external signals and supplies a GPU-focused brief.
3. Connect your local Ollama instance, choose a downloaded chat model and click **Report now**.
4. Enable **Automatic reports** and choose an interval if you want recurring reports while the page is open.

The model receives current signals, freshness, thresholds and a bounded 15-minute GPU trend summary, including sample counts and observed duration. Reports cite signal/building IDs and retain captured evidence in the report journal. Export the journal to keep it. Model text cannot overwrite GPU readings or their projection buildings.

An LLM using the monitored GPU contributes to its load and memory usage. Automatic reporting is opt-in and operates only while the page is open; it does not install a background service. The collector continues independently while its terminal is running. Ollama setup and origin help are included in Local AI. The default local collector page is preferable to an embedded or HTTPS preview for local connections.

### Integration contract

The collector uses Python's standard library and executes only a fixed, read-only `nvidia-smi --query-gpu=... --format=csv,noheader,nounits` invocation. It has no shell or GPU-control HTTP endpoint. It binds to `127.0.0.1` and accepts browser reads from local HTTP pages or local files. It does not listen on the LAN, require a cloud account, or send metrics to a remote service.

The HTML's adapter validates the telemetry shape and creates ordinary city signals with `source: "module:gpu"`. Five signals per GPU use IDs such as `gpu:nvidia-<stable-hash>:temperature`, `:utilization`, `:vram`, `:power`, and `:fan`. The first three have projection targets. The raw used/total VRAM and optional driver information remain available through the module API.

```js
// In the city page's browser console:
spatial.modules.list();
spatial.modules.gpu.configure({
  url: "http://127.0.0.1:9165",
  warningC: 80,
  criticalC: 90,
  windowMinutes: 15
});
await spatial.modules.gpu.connect();
spatial.modules.gpu.status();
spatial.modules.gpu.observe();
spatial.modules.gpu.history(); // Selected GPU, visible time window
spatial.modules.gpu.history("nvidia-<id>", 60);
spatial.modules.gpu.export("json");
spatial.modules.gpu.export("csv");
spatial.modules.gpu.focus();
spatial.modules.gpu.disconnect();

// The existing unified signal and subscription APIs still work.
spatial.signals().filter(s => s.source === "module:gpu");
const unsubscribe = spatial.subscribe(event => {
  if (event.source === "module:gpu") console.log(event);
});

// In-page dispatch, not another network server:
await spatial.request({path: "/v1/modules"});
await spatial.request({path: "/v1/modules/gpu"});
```

`GET /api/gpu` returns `protocol: "vesper-gpu/1"`, `source: "nvidia-smi"`, `synthetic: false`, a collector session ID, interval, a `latest` frame, and history. A frame includes its sequence, epoch-millisecond capture time, `ok`, error, and GPUs. If a query fails, its GPU list is empty and `ok` is false; the prior measurements do not become new live readings.

History points contain `{sequence, t, ok, values}`, with `values` keyed by stable GPU ID. Each value is an array in this order:

```text
temperatureC, utilizationPct, memoryUsedMiB, memoryTotalMiB, powerW, fanPct
```

Use `GET /api/gpu?session=<session>&after=<sequence>` to receive a delta. A new session or a cursor ahead of the collector returns `reset: true`. If requested samples expired, `historyGap: true` signals the gap. Unsupported readings are JSON `null`. The browser adapter rejects malformed, oversized, older or stale frames and never interprets feed data as commands.

Sampling increments `signalRevision`; a new projection also increments the world revision. The module has a distinct registry entry so a future CPU, service, or application collector can follow the same descriptor, connection, history and projection pattern.

### Troubleshooting

- **No readings / nvidia-smi missing:** Run `nvidia-smi` directly. Install or repair the NVIDIA driver if that fails. The collector keeps a readable error in Modules and retries. This version does not include AMD or Intel collectors. macOS GPUs are not supported by this module.
- **Some sensors unavailable:** Device, driver, virtualization and WSL support vary. Unsupported values stay unknown. Core utilization/temperature/VRAM queries can continue if the driver rejects optional power/fan fields.
- **Cannot connect:** Keep the collector terminal open and use its printed localhost URL. The HTML cannot read hardware by itself. A managed or embedded browser may restrict local-network access; open the supplied URL in your normal local browser.
- **GPU selected but offline:** It may have disappeared from a later driver query, the collector may have stopped, or data may be stale. Last known values are retained for inspection, with offline labels.
- **Port already used:** Stop the previous collector or use `--port 9166`.
- **nvidia-smi is in a custom location:** Run the collector with `--smi "/absolute/path/to/nvidia-smi"`. This is a local launch option, never a field accepted over HTTP.
- **History starts recently:** History begins when the collector starts, lasts up to one hour, and is not saved to disk automatically. Export readings you want to retain.

Telemetry fields and unsupported-value behavior follow [NVIDIA's nvidia-smi documentation](https://docs.nvidia.com/deploy/nvidia-smi/index.html). Driver CSV formats can change; the collector validates field counts and reports parsing errors. This simple module uses the installed driver utility to avoid an extra Python dependency.

## What has been tested

The collector and the page were run together against a stand-in for `nvidia-smi` that reports two made-up cards, one of them over the critical temperature and without power or fan readings. That covered: the page connecting on its own from the collector's address, both cards appearing with the right values and alert states, missing readings shown as unavailable, history and CSV export, and disconnecting. The collector's refusals were checked too: a wrong `Host` header, a request from another website, a write request, a request for another file, and a bad history cursor.

**Not tested: a real NVIDIA GPU.** Readings from a real driver, on Windows, Linux and WSL, need checking on your own machine. The Windows launcher was not run.

## License

[MIT](LICENSE)
