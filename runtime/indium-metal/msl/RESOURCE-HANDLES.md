# Resource handles and helper inlining

Texture and sampler wrapper layouts do not change. Helpers with a by-value
texture or sampler parameter are force-inlined, including parameters that are
records or arrays containing those resource wrappers. Their direct caller chain
up to and including the generated source-entry implementation is force-inlined
as well. User `noinline` (and `optnone`) is overridden on that chain, not on
unrelated functions. This makes scalar replacement recover descriptor argument
pointers instead of retaining integer copies that Vulkan logical addressing
cannot represent. There is no code-growth budget in this policy.

When a sampler reaches the AIR call from a nonnull entry argument through this
inlinable chain, its final AIR retains that argument pointer without rebuilding
state bits. That statement does not cover all samplers. The readonly-device
argument-buffer member, indexed sampler-array member, and ternary between loaded
members in the tests retain the old integer/null fallback. Arrays and ternaries
of already-nonnull entry arguments can optimize to direct pointer choices instead.
The tests distinguish those cases. Copying from the constant address space has
an existing sampler-copy-constructor limitation and is not fixed here.

After optimization a diagnostic-only audit warns by entry and AIR-call name
about integer handle reconstruction, null-sampler fallbacks, and resource loads
left in non-inlined by-value records. It follows direct calls and conservatively
considers address-taken functions with matching IR function types at indirect
calls. Warnings are grouped by entry, owning helper, AIR call, handle kind and
reason. They do not reject a source that previously compiled and are not promoted
by source `-Werror`. Translation checking and its optional strict mode remain
separate. A function-pointer LLVM reduction tests the unresolved case; no runtime
support for indirect resource helpers is claimed.

Literal constexpr samplers keep the released scalar encoding and do not warn.
This change does not emit the reference array initializer or change sampler bits.

A narrower mechanism could later pass handle pointers as extra arguments instead
of copying entire caller chains if code growth becomes a problem. This is a known
design limit and possible replacement, not a promise or a feature in this compiler.
