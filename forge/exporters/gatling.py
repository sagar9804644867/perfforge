"""Scenario -> Gatling Java DSL simulation (Gatling 3.10+).

Honest status: generated and structure-checked only. It is not executed in PerfForge's tests because running it
needs a Gatling Maven/Gradle project. LLM streaming metrics (TTFT/TPOT) are not measured in Gatling - use k6 or Locust.
"""
from __future__ import annotations

import json

from forge.exporters import ident

RUNTIME = r"""
  // ---------------------------------------------------------------- PerfForge runtime
  static String P(String n, String d) { String v = System.getProperty(n); return v == null || v.isEmpty() ? d : v; }
  static String base(String var) { String[] h = HOSTS.get(var); String port = P(var + "_port", h[2]);
    return P(var + "_protocol", h[1]) + "://" + P(var, h[0]) + (port.isEmpty() ? "" : ":" + port); }
  static final java.util.Random RND = new java.util.Random();
  static String pad(int n, int w) { String s = String.valueOf(n); while (s.length() < w) s = "0" + s; return s; }
  static String javaFmt(String f) { return java.time.format.DateTimeFormatter.ofPattern(f).withZone(java.time.ZoneOffset.UTC).format(java.time.Instant.now()); }
  static java.util.List<String> splitArgs(String s) {
    java.util.List<String> a = new java.util.ArrayList<>(); int depth = 0; StringBuilder cur = new StringBuilder();
    for (int i = 0; i < s.length(); i++) { char c = s.charAt(i);
      if (c == '\\' && i + 1 < s.length()) { cur.append(s.charAt(++i)); continue; }
      if (s.startsWith("${", i)) { depth++; cur.append("${"); i++; continue; }
      if (c == '}' && depth > 0) depth--;
      if (c == ',' && depth == 0) { a.add(cur.toString()); cur.setLength(0); } else cur.append(c); }
    a.add(cur.toString()); return a; }
  static String ev(Session s, String t) {
    if (t == null || !t.contains("${")) return t == null ? "" : t;
    StringBuilder out = new StringBuilder(); int i = 0;
    while (i < t.length()) { int j = t.indexOf("${", i); if (j < 0) { out.append(t.substring(i)); break; }
      out.append(t, i, j); int depth = 1, k = j + 2;
      while (k < t.length() && depth > 0) { if (t.startsWith("${", k)) { depth++; k += 2; continue; } if (t.charAt(k) == '}') depth--; k++; }
      out.append(one(s, t.substring(j + 2, k - 1), t.substring(j, k))); i = k; }
    return out.toString(); }
  static String one(Session s, String in, String raw) {
    if (!in.startsWith("__")) { return s.contains(in) ? String.valueOf(s.get(in).toString()) : raw; }
    java.util.regex.Matcher m = java.util.regex.Pattern.compile("^__([A-Za-z]+)(?:\\((.*)\\))?$", java.util.regex.Pattern.DOTALL).matcher(in);
    if (!m.find()) return raw;
    java.util.List<String> a = new java.util.ArrayList<>();
    if (m.group(2) != null) for (String x : splitArgs(m.group(2))) a.add(ev(s, x));
    java.util.function.IntFunction<String> g = n -> a.size() > n ? a.get(n) : "";
    switch (m.group(1)) {
      case "P": return P(g.apply(0), g.apply(1));
      case "UUID": return java.util.UUID.randomUUID().toString();
      case "time": { String f = g.apply(0); long now = System.currentTimeMillis();
        if (f.isEmpty()) return String.valueOf(now); if (f.startsWith("/")) return String.valueOf(now / Long.parseLong(f.substring(1)));
        return javaFmt(f); }
      case "RandomString": { String cs = g.apply(1).isEmpty() ? "abcdefghijklmnopqrstuvwxyz" : g.apply(1); StringBuilder r = new StringBuilder();
        int n = Integer.parseInt(g.apply(0).isEmpty() ? "8" : g.apply(0)); for (int x = 0; x < n; x++) r.append(cs.charAt(RND.nextInt(cs.length()))); return r.toString(); }
      case "changeCase": return "LOWER".equalsIgnoreCase(g.apply(1)) ? g.apply(0).toLowerCase() : g.apply(0).toUpperCase();
      case "urlencode": return java.net.URLEncoder.encode(g.apply(0), java.nio.charset.StandardCharsets.UTF_8);
      case "urldecode": return java.net.URLDecoder.decode(g.apply(0), java.nio.charset.StandardCharsets.UTF_8);
    }
    return raw; }
  static Session gen(Session s, String[][] pairs) { for (String[] p : pairs) s = s.set(p[0], ev(s, p[1])); return s; }
  static long thinkMin(long ms, int dev) { long b = Long.parseLong(P("think_ms", String.valueOf(ms))); int d = Math.max(0, Math.min(Integer.parseInt(P("think_dev_pct", String.valueOf(dev))), 100)); return Math.max(0, b - b * d / 100); }
  static long thinkMax(long ms, int dev) { long b = Long.parseLong(P("think_ms", String.valueOf(ms))); int d = Math.max(0, Math.min(Integer.parseInt(P("think_dev_pct", String.valueOf(dev))), 100)); return b + b * d / 100; }
"""


def _j(x):
    return json.dumps(x)


def to_gatling(sc):
    cls = ident(f"{sc.app}Simulation")
    L = ["// PerfForge - " + sc.app + " (Gatling Java DSL, Gatling 3.10+)  |  generated, not executed by PerfForge's tests.",
         "// Put this file in src/test/java of a Gatling Maven/Gradle project and the CSV in src/test/resources.",
         f"// Run: mvn gatling:test -Dgatling.simulationClass={cls} -Dusers=10 -Drampup=60 -Dloops=2 -Dthink_ms=0",
         "// Settings are Java system properties, like JMeter -J: users rampup loops duration target_ipm think_ms think_dev_pct pacing_ms "
         + " ".join(sc.hosts),
         "// Not covered in Gatling: LLM streaming metrics (use the k6 or Locust export for AI endpoints).",
         "import static io.gatling.javaapi.core.CoreDsl.*;",
         "import static io.gatling.javaapi.http.HttpDsl.*;",
         "import io.gatling.javaapi.core.*;",
         "import io.gatling.javaapi.http.*;",
         "import java.time.Duration;",
         "import java.util.Map;",
         "",
         f"public class {cls} extends Simulation {{",
         "  static final Map<String, String[]> HOSTS = Map.ofEntries("
         + ", ".join(f"Map.entry({_j(k)}, new String[]{{{_j(v['host'])}, {_j(v.get('protocol') or 'https')}, {_j(str(v.get('port') or ''))}}})"
                     for k, v in sc.hosts.items()) + ");"]
    L.append(RUNTIME)
    L.append(f"  static final int USERS = Integer.parseInt(P(\"users\", \"{sc.users}\")), RAMPUP = Integer.parseInt(P(\"rampup\", \"{sc.rampup_s}\")),")
    L.append(f"      LOOPS = Integer.parseInt(P(\"loops\", \"{max(1, sc.loops)}\")), DURATION = Integer.parseInt(P(\"duration\", \"{sc.duration_s}\"));")
    L.append(f"  static final long PACING_MS = Long.parseLong(P(\"pacing_ms\", \"{sc.pacing_ms}\"));")
    L.append(f"  static final double TARGET_IPM = Double.parseDouble(P(\"target_ipm\", \"{float(sc.target_ipm or 0)}\"));")
    L.append("  HttpProtocolBuilder httpProtocol = http.disableFollowRedirect().disableCaching();")
    if sc.csv_columns:
        strategy = "queue()" if sc.data_mode == "unique" else "circular()"
        L.append(f"  FeederBuilder<String> feeder = csv(P(\"data_file\", {_j(sc.csv_file)})).{strategy};")
    for t in sc.transactions:
        steps = []
        for r in t.requests:
            if r.generated:
                pairs = ", ".join("{" + _j(g[0]) + ", " + _j(g[1]) + "}" for g in r.generated)
                steps.append(f"exec(s -> gen(s, new String[][]{{{pairs}}}))")
            q = f"http({_j(r.name)}).httpRequest({_j(r.method)}, s -> base({_j(r.host_var)}) + ev(s, {_j(r.path)}))"
            for k, v in r.headers:
                q += f"\n          .header({_j(k)}, s -> ev(s, {_j(v)}))"
            if r.body:
                q += f"\n          .body(StringBody(s -> ev(s, {_j(r.body)})))"
            checks = []
            if r.assert_status:
                checks.append(f"status().is({r.assert_status})")
            for x in r.extractors:
                opt = "" if r.assert_correlations else ".optional()"
                if x.kind == "json":
                    checks.append(f"jsonPath({_j(x.expr)}).find({max(0, x.match - 1)}){opt}.saveAs({_j(x.var)})")
                elif x.where == "headers":
                    checks.append(f"headerRegex(\"Location\", {_j(x.expr)}).find({max(0, x.match - 1)}){opt}.saveAs({_j(x.var)})"
                                  " /* PerfForge: recorded in a response header - change the header name if it is not Location */")
                else:
                    checks.append(f"regex({_j(x.expr)}).find({max(0, x.match - 1)}){opt}.saveAs({_j(x.var)})")
            for p in r.fail_patterns:
                checks.append(f"substring({_j(p)}).notExists()")
            for p in r.must_contain:
                checks.append(f"substring({_j(p)}).exists()")
            if checks:
                q += "\n          .check(" + ",\n                 ".join(checks) + ")"
            steps.append(f"exec({q})")
        body = "\n        .".join(steps) if steps else "exec(s -> s)"
        chain = (f"group({_j(t.name)}).on(\n        {body})\n"
                 f"      .pause(Duration.ofMillis(thinkMin({t.think_ms}, {t.think_dev_pct})), Duration.ofMillis(thinkMax({t.think_ms}, {t.think_dev_pct})))")
        if t.repeat > 1:
            chain = f"repeat({t.repeat}).on({chain})"
        if t.percent < 100:
            chain = f"randomSwitch().on(percent({t.percent:.2f}).then({chain}))"
        L.append(f"  ChainBuilder {ident('tx_' + t.name).lower()} = {chain};")
    txs = ", ".join(ident("tx_" + t.name).lower() for t in sc.transactions) or "exec(s -> s)"
    feed = "feed(feeder)." if sc.csv_columns else ""
    L.append(f"  ChainBuilder iteration = exec(flushCookieJar()).{feed}exitBlockOnFail().on(exec({txs}));")
    L.append("  ScenarioBuilder closed = scenario(\"" + sc.app + " journey\").exec(DURATION > 0")
    L.append("      ? during(Duration.ofSeconds(DURATION)).on(pace(Duration.ofMillis(PACING_MS)).exec(iteration))")
    L.append("      : repeat(LOOPS).on(pace(Duration.ofMillis(PACING_MS)).exec(iteration)));")
    L.append("  ScenarioBuilder open = scenario(\"" + sc.app + " arrivals\").exec(iteration);")
    L.append("  {")
    L.append("    if (TARGET_IPM > 0) setUp(open.injectOpen(constantUsersPerSec(TARGET_IPM / 60.0).during(Duration.ofSeconds(DURATION > 0 ? DURATION : 600)))).protocols(httpProtocol);")
    L.append("    else setUp(closed.injectOpen(rampUsers(USERS).during(Duration.ofSeconds(Math.max(1, RAMPUP))))).protocols(httpProtocol);")
    L.append("  }")
    L.append("}")
    return cls, "\n".join(L) + "\n"
