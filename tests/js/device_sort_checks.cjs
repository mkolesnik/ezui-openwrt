// Pure device-sort ordering checks run explicitly by make, outside guarded Python units.
const fs = require("node:fs");
const vm = require("node:vm");
const devices = fs.readFileSync("ezui/static/devices-ui.js", "utf8");
const start = devices.indexOf("function deviceIpValue");
const end = devices.indexOf("\nconst deviceSortState", start);
if (start < 0 || end < 0) throw new Error("device sorting functions not found");

vm.runInNewContext(devices.slice(start, end) + `
function row(id, fields = {}) {
  const speed = fields.down === undefined && fields.up === undefined
    ? null
    : { dataset: { downBps: String(fields.down || 0), upBps: String(fields.up || 0) } };
  return {
    id,
    dataset: { name: fields.name || "", mac: fields.mac || "", ip: fields.ip || "" },
    querySelector(selector) {
      return selector === "[data-device-speed]" ? speed : null;
    },
  };
}
function order(rows, key, dir) {
  return [...rows]
    .sort((left, right) => compareDeviceRows(left, right, key, dir))
    .map((item) => item.id)
    .join(",");
}
function check(label, actual, expected) {
  if (actual !== expected) {
    console.error(label, "expected", expected, "got", actual);
    process.exit(1);
  }
}
const ipRows = [
  row("a", { ip: "10.99.0.2" }),
  row("b", { ip: "10.99.0.186" }),
  row("c", { ip: "10.99.0.208" }),
  row("d", { ip: "10.99.0.10" }),
  row("e"),
  row("f", { ip: "10.99.0.999" }),
];
check("ip ascending", order(ipRows, "ip", "ascending"), "a,d,b,c,e,f");
check("ip descending", order(ipRows, "ip", "descending"), "c,b,d,a,e,f");

const nameRows = [
  row("a", { name: "Kid 10" }),
  row("b", { name: "alpha" }),
  row("c", { name: "Kid 2" }),
  row("d"),
  row("e", { name: "Beta" }),
];
check("name ascending", order(nameRows, "name", "ascending"), "b,e,c,a,d");
check("name descending", order(nameRows, "name", "descending"), "a,c,e,b,d");

const macRows = [
  row("a", { mac: "AA:BB:CC:DD:EE:02" }),
  row("b", { mac: "02:11:22:33:44:55" }),
  row("c", { mac: "aa:00:00:00:00:01" }),
  row("d"),
];
check("mac ascending", order(macRows, "mac", "ascending"), "b,c,a,d");
check("mac descending", order(macRows, "mac", "descending"), "a,c,b,d");

const rateRows = [
  row("a", { down: 900, up: 10000000 }),
  row("b", { down: 0, up: 900 }),
  row("c", { down: 10000000, up: 0 }),
  row("d", { down: 1200, up: 1200 }),
  row("e"),
];
check("down ascending", order(rateRows, "down", "ascending"), "b,a,d,c,e");
check("down descending", order(rateRows, "down", "descending"), "c,d,a,b,e");
check("up ascending", order(rateRows, "up", "ascending"), "c,b,d,a,e");
check("up descending", order(rateRows, "up", "descending"), "a,d,b,c,e");
`, { console, process });
console.log("PASS device sort ordering");
