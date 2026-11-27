// Runs PerfForge's two JMeter LLM scripts (streaming sampler + metrics post-processor) EXACTLY as written in a .jmx,
// with stand-ins for JMeter's SampleResult / vars / props, against a live endpoint.
//   groovy tests/groovy/llm_check.groovy script.jmx <host> <port>
import groovy.xml.XmlSlurper
def jmx = new XmlSlurper().parse(new File(args[0]))
def scriptOf = { String mark -> jmx.'**'.find { it.name() in ['JSR223Sampler', 'JSR223PostProcessor'] && it.stringProp.find { p -> p.@name == 'script' }.text().contains(mark) }.stringProp.find { it.@name == 'script' }.text() }
def paramsOf = { String mark -> jmx.'**'.find { it.name() == 'JSR223Sampler' && it.stringProp.find { p -> p.@name == 'script' }.text().contains(mark) }.stringProp.find { it.@name == 'parameters' }.text() }
class SR {   // the parts of org.apache.jmeter.samplers.SampleResult the scripts use
    long start, end, latency = -1; byte[] data = new byte[0]; String code = '', msg = '', headers = ''; boolean ok = true
    void sampleStart() { start = System.currentTimeMillis() }
    void sampleEnd() { end = System.currentTimeMillis() }
    void latencyEnd() { latency = System.currentTimeMillis() - start }
    long getLatency() { latency } ; long getTime() { end - start }
    void setResponseData(byte[] b) { data = b } ; String getResponseDataAsString() { new String(data, 'UTF-8') }
    void setResponseCode(String c) { code = c } ; void setResponseMessage(String m) { msg = m } ; void setResponseHeaders(String h) { headers = h }
    void setSuccessful(boolean b) { ok = b } ; void setSamplerData(String s) {} ; void setURL(URL u) {} ; void setDataType(String t) {}
}
class V extends HashMap<String, String> { String get(String k) { super.get(k) } ; void put2(String k, String v) { put(k, v) } }
int fails = 0
def check = { boolean c, String m -> println((c ? '  PASS  ' : '  FAIL  ') + m); if (!c) fails++ }
def vars = new V()
vars.put('__llm_proto', 'http'); vars.put('__llm_host', args[1]); vars.put('__llm_port', args[2]); vars.put('__llm_path', '/api/login')
vars.put('__llm_headers', 'Content-Type: application/json'); vars.put('__llm_body', '{"username":"asha","password":"Asha@123"}')
def sr = new SR(); def props = new Properties()
new GroovyShell(new Binding([vars: vars, props: props, SampleResult: sr, Parameters: 'POST'])).evaluate(scriptOf('forge:llm-sampler'))
String tok = (sr.getResponseDataAsString() =~ /"access_token":\s*"([^"]+)"/)[0][1]
def cid = { -> vars.put('__llm_path', '/api/conversations'); vars.put('__llm_headers', 'Content-Type: application/json\nAuthorization: Bearer ' + tok); vars.put('__llm_body', '{}')
  def s2 = new SR(); new GroovyShell(new Binding([vars: vars, props: props, SampleResult: s2, Parameters: 'POST'])).evaluate(scriptOf('forge:llm-sampler'))
  (s2.getResponseDataAsString() =~ /"id":\s*"([^"]+)"/)[0][1] }()
vars.put('__llm_path', '/v1/chat/completions')
vars.put('__llm_headers', 'Content-Type: application/json\nAccept: text/event-stream\nAuthorization: Bearer ' + tok + '\nHost: ignored')
vars.put('__llm_body', '{"model":"gpt-4o-mini","conversation_id":"' + cid + '","stream":true,"messages":[{"role":"user","content":"Hi"}]}')
sr = new SR()
new GroovyShell(new Binding([vars: vars, props: props, SampleResult: sr, Parameters: paramsOf('forge:llm-sampler')])).evaluate(scriptOf('forge:llm-sampler'))
check(sr.code == '200' && sr.ok, "sampler: HTTP ${sr.code}")
check(sr.getLatency() >= 140 && sr.getLatency() < 400, "sampler latency = time to first token: ${sr.getLatency()} ms (server waits 150 ms)")
check(sr.getTime() >= 480, "sampler total time ${sr.getTime()} ms (150 + 24 tokens x 15 ms)")
new GroovyShell(new Binding([vars: vars, prev: sr, props: props])).evaluate(scriptOf('forge:llm - '))
check(vars.get('llm_tokens') == '24', "post-processor tokens = ${vars.get('llm_tokens')} (usage.completion_tokens)")
check(vars.get('llm_ttft_ms') == String.valueOf(sr.getLatency()), "post-processor ttft = ${vars.get('llm_ttft_ms')} ms")
double tpot = vars.get('llm_tpot_ms') as double
check(tpot >= 12 && tpot <= 25, "post-processor TPOT = ${tpot} ms (server: 15 ms/token)")
check((vars.get('llm_tokens_per_s') as double) > 20, "tokens/s = ${vars.get('llm_tokens_per_s')}")
def bad = new SR(); bad.sampleStart(); bad.latencyEnd(); bad.setResponseData('{"error":"x"}'.getBytes()); bad.sampleEnd()
new GroovyShell(new Binding([vars: vars, prev: bad, props: props])).evaluate(scriptOf('forge:llm - '))
check(!bad.ok, 'no tokens -> sample marked failed')
println(fails ? "GROOVY LLM: FAILURES ${fails}" : 'GROOVY LLM: ALL PASSED')
System.exit(fails ? 1 : 0)
