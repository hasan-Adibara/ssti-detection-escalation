# SSTI: detection ladders, engine fingerprints, and the walk to code execution

Server-side template injection hides in the features teams forget are templates: email bodies with variable substitution, PDF and invoice generators, CMS preview panes, theme editors, marketing-content fields, error pages composed from user input. Detection is easy once you probe correctly; the real work is the engine fingerprint and the escalation chain, which differ enough per engine that a generic payload list is worse than useless -- it trips filters, burns requests, and teaches you nothing. My operating thesis after years of chasing these: SSTI is never a filter problem, it is a design decision -- the developer decided user input and program code should pass through the same compiler -- and no amount of payload hygiene fixes a design decision. What follows is the ladder my team climbs in order, the engine-specific escalation mechanics, and the blind variants that most testers walk past.

## The detection ladder, in order

Step one is confirming evaluation, not engine identity. Submit syntactically inert arithmetic markers for the engine families -- `{{7*7}}` (Jinja2/Twig), `${7*7}` (Freemarker/Thymeleaf/Velocity-adjacent), `<%= 7*7 %>` (ERB), `#{7*7}` (Ruby interpolation and some Freemarker string contexts), `#set($x=7*7)` for Velocity -- and look for the 49. Differing results between families narrow the engine before you fire anything aggressive. Step two is fingerprinting through the error surface: a deliberate syntax error in Jinja2 produces a `jinja2.exceptions.TemplateSyntaxError` traceback that often names the template path and line; Twig names itself and its Symfony integration; Freemarker errors surface `freemarker.core` in the stack with the template name; ERB surfaces `SyntaxError` from `erb.rb`. The errors also map the injection context -- raw text block, attribute value, or inside a code position -- which changes the breakout syntax completely. What I watch teams get wrong: they fire the full RCE payload from a cheat sheet as the first request, the WAF or a sandbox eats it, and they conclude there is no SSTI when detection never actually happened. Two inert requests before any live payload, every time.

## Escalation per engine family

Python and Jinja2: the canonical path is the class-walker -- `{{ ''.__class__.__mro__[1].__subclasses__() }}` enumerates loaded classes, and from there you reach one that touches `subprocess` or `os`. Jinja2's SandblockedEnvironment (SandboxedEnvironment) blocks attribute traversal into unsafe names, but it has a long bypass history and unsandboxed apps (the majority) leave `config`, `lipsum`, and `cycler` globals exposed. Twig on Symfony historically offered the `_self` environment object in older versions; modern Twig escalates through the `filter`/`map` callbacks reaching PHP functions where the security policy permits. Freemarker on Java is the most direct engine in the field: its `Execute` utility (`<#assign ex="freemarker.template.utility.Execute"?new()>${ex("id")}`) and the `?new` builtin over arbitrary classes mean template authorship is code execution unless the classloader is restricted -- the `NewBuiltinClassResolver` setting (UNRESTRICTED_RESOLVER versus SAFER_RESOLVER) decides it, and it is frequently left at default. Thymeleaf is subtler: it only preprocesses expressions in `__${...}__` form, and user input landing in a fragment expression (`th:fragment`/`~{...}`) is the usual reachable sink. ERB on Ruby is `<%= system(...) %>` if the binding allows, which it usually does because ERB was never designed as a sandbox. Java stacks deserve patience: the classpath is enormous, and an arbitrary-object path often needs two or three hops through utility classes before the process spawn.

```
# Jinja2: enumerate classes reachable from an empty string's MRO
{{ ''.__class__.__mro__[1].__subclasses__() }}
# Freemarker: direct Execute utility instantiation
<#assign ex="freemarker.template.utility.Execute"?new()>${ex("id")}
# ERB: binding permitting, this is simply Ruby
<%= `id` %>
```

## The blind and cached variants

Not every SSTI echoes. When output is written to a file, sent by email, or stored for later rendering, the classic blind channels apply: time-based probes (an expression that sleeps or loops -- `{{ range(1,900000000)|sum }}`-style CPU burn in Jinja2, `Thread.sleep` reachability on Java), OOB callbacks through any template function that performs I/O or HTTP, and differential rendering across two requests that hit the same stored template. The stored case changes the risk model completely: you are not injecting into your own response, you are poisoning a template other users or the platform will render, which turns a self-inflected bug into a persistent compromise of other sessions. Test where the template is persisted and who renders it before dismissing a non-echoing injection point as inert. The cached variant is nastier: some CMS platforms cache the *rendered* template, so a probe injected once fires for every subsequent viewer, and your arithmetic marker shows up in someone else's page -- which is evidence you must handle carefully, because persistent template state can break a production page and that is your problem, not the client's.

## Mapping the injection surface

The injection points cluster where templates and user input meet by design: customization features (email templates, invoice branding, PDF headers), internationalization strings that pass through formatting engines, and -- the one people miss -- error-message templates that interpolate user-controlled values. The probe matrix that covers the families in two requests each:

```
# round 1: arithmetic markers per family, one field at a time
{{7*7}}   ${7*7}   #{7*7}   <%= 7*7 %>   #set($x=7*7)$x
# round 2: syntax-error fingerprinting (engine names itself)
{{ '' }}  ${}      <% %>    {# comment #}
```

Ask which components render anything with `render`-style semantics, and feed each a unique arithmetic marker per family. One observation: these surfaces are low-traffic and lightly monitored by design, because they are admin-facing or internal-facing, so your probes are less likely to trip detection -- which cuts both ways, since the compromise itself would be equally quiet. That is exactly the attacker economics: one customization field, no exploit chain, full code execution inside the application tier. When I inherit a target from another tester, the template surfaces are the first place I re-check, because they sit in product features that change every release and are rarely covered by anyone's regression suite.

## The report-grade confirmation standard

What makes an SSTI finding survive triage is the same discipline as any injection class: prove evaluation, then prove impact, and keep the payloads reversible. My confirmation sequence ends with a self-contained proof that names the engine and the context in one response -- for Jinja2, an expression that concatenates the engine's version or the template name into the rendered output; for Freemarker, `.get_template_name()`-adjacent introspection where reachable. Record the exact marker that first produced arithmetic output, because the remediation team will want the minimal reproducer, not the exploit chain. And distinguish clearly in the write-up between template evaluation confirmed (Low on a low-sensitivity field) and code execution proven (Critical, full stop) -- clients downgrade SSTI reports constantly when the tester never got past `7*7`, and the downgrade is fair if you could not show the walk.

## Sandbox reality and what it means

Defenders consistently make two errors. First, they assume the template engine is safe because it is sandboxed -- Jinja2's SandboxedEnvironment and Twig's sandbox policy are real mitigations, but both have published bypass history, and sandbox configuration drifts with every engine upgrade. Second, they fix the visible feature and leave the sibling features, because the vulnerability is not in one field but in the architectural decision to pass user input through a template engine at all. The durable fixes are structural: never pass raw user input as template source -- pass it as data to a fixed template (`render_template_string` fed a constant, with user input as the context variable, is safe; the reverse is not); restrict the engine to a locked-down environment with `SandboxedEnvironment` plus an attribute allowlist; and treat any feature that lets users author template syntax as equivalent to letting them author code -- because it is. What remains observable when the attack succeeds is the rendering telemetry itself:

| Signal | Telemetry | Meaning | Noise |
|---|---|---|---|
| 7*7-class arithmetic in parameters | WAF/app logs, body inspection | SSTI probing | medium (scanners) |
| Template exception naming engine | app error log, `TemplateSyntaxError` | fingerprinting in progress | low |
| Sandbox attribute-error strings | `SecurityError`/`attr` warnings | sandbox escape attempt | low |
| New outbound connections from app tier | Sysmon Event ID 3, egress logs | OOB confirmation or payload fetch | very low |
| Rendered template changing for other users | CMS audit log, cache diff | stored template poisoning | none |

One write-up changed how I handle these: on a media-sector engagement the SSTI lived in a "sender name" field of an email campaign builder, and the first two testers before me had tested the *body* field and reported the feature clean. The engine evaluates every interpolated field in the template, not the one with the big text box -- so when you find one SSTI, check every feature built on the same rendering call, because one sink is rarely alone.

**Template injection is not a filter problem -- it is the moment a developer decided user input and program code should go through the same compiler, and no payload list fixes a design decision.**

---

**Hasan Adibara** -- Pentest Team Lead (MTN Irancell), Red Team Operations, Web & Network Penetration Testing. PTES / OWASP / MITRE ATT&CK.
