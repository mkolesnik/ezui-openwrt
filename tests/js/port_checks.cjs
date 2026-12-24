// Pure validation checks run explicitly by make, outside guarded Python units.
const fs = require("node:fs");
const vm = require("node:vm");
const ui = fs.readFileSync("ezui/static/ui.js", "utf8");
const table = fs.readFileSync("ezui/static/table-add.js", "utf8");
const portStart = ui.indexOf("function portOk");
const port = ui.slice(portStart, ui.indexOf("\n}\n", portStart) + 3);
const htmlStart = table.indexOf("function htmlPortOk");
const html = table.slice(htmlStart, table.indexOf("\nfunction draftCells", htmlStart));
vm.runInNewContext(port + `
const cases = [
  ["", true],
  ["445", true],
  ["445, 139", true],
  ["8000-8010", true],
  ["0", false],
  ["65536", false],
  ["10-5", false],
  ["445,,139", false],
  ["abc", false],
  ["   ", false],
];
for (const [value, ok] of cases) {
  if (portOk(value) !== ok) {
    console.error(JSON.stringify(value), portOk(value));
    process.exit(1);
  }
}
`, {console, process});
console.log("PASS browser port validation");
vm.runInNewContext(port + html + `
const htmlCases = [
  [{ value: "" }, true],
  [{ value: "   " }, false],
  [{ value: "abc" }, false],
  [{ value: "445, 139" }, true],
  [{ value: "0" }, false],
  [{ value: "10-5" }, false],
];
for (const [input, ok] of htmlCases) {
  if (htmlPortOk(input) !== ok) {
    console.error(JSON.stringify(input.value), htmlPortOk(input));
    process.exit(1);
  }
}
`, {console, process});
console.log("PASS HTML port validation");

const devices = fs.readFileSync("ezui/static/devices-ui.js", "utf8");
const kidStart = devices.indexOf("function kidNamePrefixOk");
const kid = devices.slice(kidStart, devices.indexOf("\n}\n", kidStart) + 3);
vm.runInNewContext(kid + `
const cases = [
  ["", true],
  ["Sam", true],
  ["Kid 2", true],
  ["O'Neil", true],
  ["🦊", true],
  ["🦊".repeat(32), true],
  ["🦊".repeat(33), false],
  ["x".repeat(32), true],
  ["x".repeat(33), false],
  ["line\\nbreak", false],
  ["tab\\tname", false],
];
for (const [value, ok] of cases) {
  if (kidNamePrefixOk(value) !== ok) {
    console.error(JSON.stringify(value), kidNamePrefixOk(value));
    process.exit(1);
  }
}
`, {console, process});
console.log("PASS parental name prefix validation");

const displayStart = devices.indexOf("function displayNamePrefixOk");
const display = devices.slice(displayStart, devices.indexOf("\n}\n", displayStart) + 3);
vm.runInNewContext(display + `
const cases = [
  ["", true],
  ["Kids DNS", true],
  ["Enfants 👦", true],
  ["é".repeat(61), true],
  ["é".repeat(62), false],
  ["x".repeat(122), true],
  ["x".repeat(123), false],
  ["line\\nbreak", false],
  ["tab\\tname", false],
];
for (const [value, ok] of cases) {
  if (displayNamePrefixOk(value) !== ok) {
    console.error(JSON.stringify(value), displayNamePrefixOk(value));
    process.exit(1);
  }
}
`, {console, process, TextEncoder});
console.log("PASS firewall display name prefix validation");

const domainStart = table.indexOf("function normalizeDomain");
const problemStart = table.indexOf("function domainProblem", domainStart);
const domain = table.slice(domainStart, table.indexOf("\n}\n", problemStart) + 3);
vm.runInNewContext(domain + `
const cases = [
  ["例子.测试", true],
  ["Bücher.example", true],
  ["ß.example", true],
  ["☃.net", true],
  ["EXAMPLE.com", true],
  ["example.com.", true],
  ["", false],
  ["https://example.com", false],
  ["a@b.com", false],
  ["example.com\\\\", false],
  ["example.com/path", false],
  ["a..b", false],
  ["1.2.3.4", false],
  ["example.0", false],
  ["foo_bar.com", false],
  ["a b.com", false],
  ["line\\nbreak", false],
  ["x".repeat(64) + ".com", false],
];
for (const [value, ok] of cases) {
  if ((domainProblem(value) === "") !== ok) {
    console.error(JSON.stringify(value), domainProblem(value));
    process.exit(1);
  }
}
if (normalizeDomain("ß.example") !== "xn--zca.example") {
  console.error("domain normalization mismatch", normalizeDomain("ß.example"));
  process.exit(1);
}
`, {console, process, URL, t: (key) => key});
console.log("PASS adblock domain validation");


const picker = fs.readFileSync("ezui/static/network-picker.js", "utf8");
const pickerStart = picker.indexOf("function range");
const pickerEnd = picker.indexOf("\nfunction usedNets", pickerStart);
if (pickerStart < 0 || pickerEnd < 0) throw new Error("network picker helpers not found");
vm.runInNewContext(picker.slice(pickerStart, pickerEnd) + `
const ends = legalEnds(192, 168, 0, 0).map((item) => item.prefix);
if (JSON.stringify(ends) !== JSON.stringify([24, 23, 22, 21, 20, 19, 18, 17, 16])) {
  console.error("prefix range mismatch", ends);
  process.exit(1);
}
const expert = netSpan(10, 77, 44, 128, 25);
if (!expert || expert[0] !== ((10 << 24) + (77 << 16) + (44 << 8) + 128)) {
  console.error("expert prefix span rejected", expert);
  process.exit(1);
}
`, {console, process});
console.log("PASS network prefix range and expert prefix");
