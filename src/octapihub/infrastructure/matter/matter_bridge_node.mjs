// Local Matter 1.2 Bridge process for OctaPiHub (JSON-lines stdio IPC).
// Requires Node.js >= 20 and `@matter/main` installed locally on the Raspberry Pi.

import readline from "node:readline";

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

let matterMain;
try {
  matterMain = await import("@matter/main");
} catch (err) {
  emit({ type: "error", code: "CH-MAT-002", message: "@matter/main is not installed" });
  process.exit(2);
}

const { ServerNode, Endpoint } = matterMain;
const { AggregatorEndpoint } = await import("@matter/main/endpoints/aggregator");
const { OnOffPlugInUnitDevice } = await import("@matter/main/devices/on-off-plug-in-unit");
const { TemperatureSensorDevice } = await import("@matter/main/devices/temperature-sensor");
const { HumiditySensorDevice } = await import("@matter/main/devices/humidity-sensor");
const { PressureSensorDevice } = await import("@matter/main/devices/pressure-sensor");
const { BridgedDeviceBasicInformationServer } = await import(
  "@matter/main/behaviors/bridged-device-basic-information"
);

let server = null;
const faceEndpoints = new Map();
const sensorEndpoints = new Map();

async function startBridge(cfg) {
  if (server) {
    await server.close();
    server = null;
    faceEndpoints.clear();
    sensorEndpoints.clear();
  }

  server = await ServerNode.create({
    id: "octapihub-matter-bridge",
    network: { port: cfg.port },
    commissioning: {
      passcode: cfg.passcode,
      discriminator: cfg.discriminator,
    },
    productDescription: {
      name: cfg.device_name || "OctaPiHub",
      deviceType: AggregatorEndpoint.deviceType,
    },
    basicInformation: {
      vendorName: "OctaPiHub",
      vendorId: cfg.vendor_id,
      nodeLabel: cfg.device_name || "OctaPiHub",
      productName: "OctaPiHub Local Bridge",
      productId: cfg.product_id,
      serialNumber: "octapihub-local-1",
    },
  });

  const aggregator = new Endpoint(AggregatorEndpoint, { id: "aggregator" });
  await server.add(aggregator);

  for (const cube of cfg.cubes || []) {
    for (let face = 1; face <= 8; face++) {
      const id = `cube-${cube.name.replace(/[^a-zA-Z0-9_-]/g, "_")}-f${face}`;
      const ep = new Endpoint(
        OnOffPlugInUnitDevice.with(BridgedDeviceBasicInformationServer),
        {
          id,
          bridgedDeviceBasicInformation: {
            nodeLabel: `${cube.name} Seite ${face}`,
            reachable: true,
          },
          onOff: { onOff: false },
        },
      );
      ep.events.onOff.onOff$Changed.on((value) => {
        if (value) {
          emit({ type: "trigger", cube: cube.name, face });
        }
      });
      await aggregator.add(ep);
      faceEndpoints.set(`${cube.name}:${face}`, ep);
    }
  }

  if (cfg.expose_sensors) {
    const tempEp = new Endpoint(
      TemperatureSensorDevice.with(BridgedDeviceBasicInformationServer),
      {
        id: "sensehat-temperature",
        bridgedDeviceBasicInformation: { nodeLabel: "OctaPiHub Temperatur", reachable: true },
      },
    );
    const humEp = new Endpoint(
      HumiditySensorDevice.with(BridgedDeviceBasicInformationServer),
      {
        id: "sensehat-humidity",
        bridgedDeviceBasicInformation: { nodeLabel: "OctaPiHub Luftfeuchte", reachable: true },
      },
    );
    const pressEp = new Endpoint(
      PressureSensorDevice.with(BridgedDeviceBasicInformationServer),
      {
        id: "sensehat-pressure",
        bridgedDeviceBasicInformation: { nodeLabel: "OctaPiHub Luftdruck", reachable: true },
      },
    );
    await aggregator.add(tempEp);
    await aggregator.add(humEp);
    await aggregator.add(pressEp);
    sensorEndpoints.set("temperature", tempEp);
    sensorEndpoints.set("humidity", humEp);
    sensorEndpoints.set("pressure", pressEp);
  }

  await server.start();
  emit({
    type: "ready",
    commissioned: Boolean(server.state?.commissioning?.commissioned),
    endpoints: faceEndpoints.size + sensorEndpoints.size,
  });
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", async (line) => {
  if (!line.trim()) return;
  try {
    const msg = JSON.parse(line);
    if (msg.type === "configure") {
      await startBridge(msg);
    } else if (msg.type === "cube_face") {
      for (let f = 1; f <= 8; f++) {
        const ep = faceEndpoints.get(`${msg.cube}:${f}`);
        if (ep) {
          await ep.set({ onOff: { onOff: f === msg.face } });
        }
      }
    } else if (msg.type === "sensor_update") {
      if (typeof msg.temperature === "number" && sensorEndpoints.has("temperature")) {
        await sensorEndpoints
          .get("temperature")
          .set({ temperatureMeasurement: { measuredValue: Math.round(msg.temperature * 100) } });
      }
      if (typeof msg.humidity === "number" && sensorEndpoints.has("humidity")) {
        await sensorEndpoints
          .get("humidity")
          .set({ relativeHumidityMeasurement: { measuredValue: Math.round(msg.humidity * 100) } });
      }
      if (typeof msg.pressure === "number" && sensorEndpoints.has("pressure")) {
        await sensorEndpoints
          .get("pressure")
          .set({ pressureMeasurement: { measuredValue: Math.round(msg.pressure) } });
      }
    } else if (msg.type === "stop") {
      if (server) await server.close();
      process.exit(0);
    }
  } catch (err) {
    emit({ type: "error", code: "CH-MAT-001", message: String(err?.message || err) });
  }
});
