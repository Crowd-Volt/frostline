; Own LLVM reduction of a resource helper reached through a function pointer.
; Volatile load prevents devirtualization; this is not a shader execution test.
target datalayout = "e-p:64:64-i64:64-n8:16:32:64"
target triple = "spir64-unknown-unknown"
%"struct.metal::texture2d" = type { ptr addrspace(1) }
%"struct.metal::sampler" = type { ptr addrspace(2), i64 }
%struct.Pair = type { %"struct.metal::texture2d", %"struct.metal::sampler" }
@callback = internal global ptr @sample_helper

define <4 x float> @indirect_entry(ptr addrspace(1) %image, ptr addrspace(2) nonnull %state) {
  %pair = alloca %struct.Pair, align 8
  store ptr addrspace(1) %image, ptr %pair
  %s = getelementptr %struct.Pair, ptr %pair, i32 0, i32 1, i32 0
  store ptr addrspace(2) %state, ptr %s
  %st = getelementptr %struct.Pair, ptr %pair, i32 0, i32 1, i32 1
  store i64 0, ptr %st
  %function = load volatile ptr, ptr @callback
  %result = call <4 x float> %function(ptr byval(%struct.Pair) align 8 %pair)
  ret <4 x float> %result
}

define internal <4 x float> @sample_helper(ptr byval(%struct.Pair) align 8 %pair) noinline {
  %image = load ptr addrspace(1), ptr %pair
  %s = getelementptr %struct.Pair, ptr %pair, i32 0, i32 1, i32 0
  %state = load ptr addrspace(2), ptr %s
  %st = getelementptr %struct.Pair, ptr %pair, i32 0, i32 1, i32 1
  %bits = load i64, ptr %st
  %missing = icmp eq ptr addrspace(2) %state, null
  %fallback = inttoptr i64 %bits to ptr addrspace(2)
  %actual = select i1 %missing, ptr addrspace(2) %fallback, ptr addrspace(2) %state
  %result = call <4 x float> @air.sample_texture_2d.v4f32(ptr addrspace(1) %image, ptr addrspace(2) %actual, <2 x float> zeroinitializer, i1 true, <2 x i32> zeroinitializer, i1 false, float 0.0, float 0.0, i32 0)
  ret <4 x float> %result
}
declare <4 x float> @air.sample_texture_2d.v4f32(ptr addrspace(1), ptr addrspace(2), <2 x float>, i1, <2 x i32>, i1, float, float, i32)

!air.fragment = !{!0}
!0 = !{ptr @indirect_entry, !1, !3}
!1 = !{!2}
!2 = !{!"air.render_target", i32 0, i32 0, !"air.arg_type_name", !"float4", !"air.arg_name", !"color"}
!3 = !{!4, !5}
!4 = !{i32 0, !"air.texture", !"air.location_index", i32 0, i32 1, !"air.sample", !"air.arg_type_name", !"texture2d<float, sample>", !"air.arg_name", !"image"}
!5 = !{i32 1, !"air.sampler", !"air.location_index", i32 0, i32 1, !"air.arg_type_name", !"sampler", !"air.arg_name", !"state"}
