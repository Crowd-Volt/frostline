// Frostline flmslc (lab 3 v45): opt plugin, two function passes. License: 0BSD (Frostline).
//
// flmsl-infer-as: C++ for OpenCL leaves pointers in the generic address space (4) where MSL has none; after everything is
//   inlined into the entry points, InferAddressSpaces with flat address space 4 rewrites them to the concrete space they
//   came from (device 1, constant 2, threadgroup 3, thread 0), as AIR has them. Ubuntu's LLVM 19 has no SPIR-V target,
//   so opt cannot learn the flat space from a target; this pass names it.
// flmsl-ptr-offsets: a phi or select of device/constant pointers (an iterator loop such as MapLibre's upper_bound over a
//   buffer array) becomes a phi or select of i64 byte offsets from the one base pointer they all derive from, and each
//   use sees `getelementptr i8, base, offset`. Iridium types every buffer access from its getelementptr; a pointer phi
//   has no pointee it can recover. InstCombine afterwards folds the ptrtoint differences and pointer compares.
// Build: clang++-19 -shared -fPIC -O2 $(llvm-config-19 --cxxflags) flmsl-plugin.cpp -o flmsl-plugin.so
// Use:   opt-19 -load-pass-plugin=./flmsl-plugin.so -passes='function(flmsl-infer-as,flmsl-ptr-offsets)' ...
#include "llvm/IR/Dominators.h"
#include "llvm/Support/ErrorHandling.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/NoFolder.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/Operator.h"
#include "llvm/IR/PassManager.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Passes/PassPlugin.h"
#include "llvm/Transforms/Scalar/InferAddressSpaces.h"
#include "llvm/Analysis/Utils/Local.h"
#include <map>
#include <set>

using namespace llvm;

namespace {

struct PtrOffsets : PassInfoMixin<PtrOffsets> {
	// the base a pointer value derives from through getelementptr, phi and select; nullptr if they disagree
	static Value* baseOf(Value* v, std::set<Value*>& seen) {
		if (!seen.insert(v).second) return v;  // a cycle through a phi: neutral, resolved by the other incoming values
		if (auto* g = dyn_cast<GEPOperator>(v)) return baseOf(g->getPointerOperand(), seen);
		if (auto* p = dyn_cast<PHINode>(v)) {
			Value* base = nullptr;
			for (Value* in: p->incoming_values()) {
				Value* b = baseOf(in, seen);
				if (b == p) continue;
				if (base && b != base) return nullptr;
				base = b;
			}
			return base ? base : p;
		}
		if (auto* s = dyn_cast<SelectInst>(v)) {
			Value* a = baseOf(s->getTrueValue(), seen);
			Value* b = baseOf(s->getFalseValue(), seen);
			if (a == s) return b;
			if (b == s) return a;
			return a == b ? a : nullptr;
		}
		return v;
	}

	PreservedAnalyses run(Function& f, FunctionAnalysisManager& am) {
		const DataLayout& dl = f.getParent()->getDataLayout();
		std::vector<Instruction*> roots;
		for (auto& bb: f)
			for (auto& i: bb)
				if ((isa<PHINode>(i) || isa<SelectInst>(i)) && i.getType()->isPointerTy() && i.getType()->getPointerAddressSpace() != 0)
					roots.push_back(&i);
		if (roots.empty()) return PreservedAnalyses::all();
		auto& dt = am.getResult<DominatorTreeAnalysis>(f);
		bool changed = false;
		for (Instruction* root: roots) {
			if (!root->getParent()) continue;  // already rewritten as part of another group
			std::set<Value*> seen;
			Value* base = baseOf(root, seen);
			if (!base || base == root) continue;
			if (auto* bi = dyn_cast<Instruction>(base); bi && !dt.dominates(bi, root)) continue;
			// the group: every phi/select reached from the root that derives from the same base
			std::vector<Instruction*> group;
			for (Value* v: seen)
				if (auto* i = dyn_cast<Instruction>(v); i && (isa<PHINode>(i) || isa<SelectInst>(i)) && i->getType() == root->getType())
					group.push_back(i);
			Type* i64 = Type::getInt64Ty(f.getContext());
			std::map<Value*, Value*> offsets;
			// offsets for the phis/selects first (placeholders), so cycles resolve
			for (Instruction* i: group) {
				if (auto* p = dyn_cast<PHINode>(i)) offsets[i] = PHINode::Create(i64, p->getNumIncomingValues(), p->getName() + ".off", p);
			}
			std::function<Value*(Value*, Instruction*)> offsetOf = [&](Value* v, Instruction* at) -> Value* {
				if (v == base) return ConstantInt::get(i64, 0);
				auto it = offsets.find(v);
				if (it != offsets.end()) return it->second;
				if (auto* s = dyn_cast<SelectInst>(v)) {
					Value* a = offsetOf(s->getTrueValue(), s);
					Value* b = offsetOf(s->getFalseValue(), s);
					auto* r = SelectInst::Create(s->getCondition(), a, b, s->getName() + ".off", s);
					return offsets[v] = r;
				}
				if (auto* g = dyn_cast<GetElementPtrInst>(v)) {
					Value* inner = offsetOf(g->getPointerOperand(), g);
					IRBuilder<> b(g);
					Value* step = emitGEPOffset(&b, dl, cast<User>(g), true);
					step = b.CreateSExtOrTrunc(step, i64);
					return offsets[v] = b.CreateAdd(inner, step, g->getName() + ".off");
				}
				return nullptr;
			};
			bool ok = true;
			for (Instruction* i: group) {
				if (auto* p = dyn_cast<PHINode>(i)) {
					auto* op = cast<PHINode>(offsets[i]);
					for (unsigned k = 0; k < p->getNumIncomingValues(); ++k) {
						Value* in = p->getIncomingValue(k);
						Instruction* term = p->getIncomingBlock(k)->getTerminator();
						Value* o = offsetOf(in, term);
						if (!o) { ok = false; break; }
						op->addIncoming(o, p->getIncomingBlock(k));
					}
				} else if (!offsetOf(i, i)) {
					ok = false;
				}
				if (!ok) break;
			}
			if (!ok) {
				for (auto& [v, o]: offsets) if (auto* oi = dyn_cast<Instruction>(o); oi && oi->use_empty()) oi->eraseFromParent();
				continue;
			}
			// every use of a group member sees base + offset
			for (Instruction* i: group) {
				Instruction* at = isa<PHINode>(i) ? &*i->getParent()->getFirstInsertionPt() : i->getNextNode();
				IRBuilder<> b(at);
				Value* ptr = b.CreateGEP(b.getInt8Ty(), base, offsets[i], i->getName() + ".ptr");
				i->replaceAllUsesWith(ptr);
			}
			for (Instruction* i: group) if (i->use_empty()) i->eraseFromParent();
			changed = true;
		}
		if (!changed) return PreservedAnalyses::all();
		PreservedAnalyses pa; pa.preserveSet<CFGAnalyses>(); return pa;
	}
};

// Keep constant-offset Workgroup accesses typed without modifying a constant
// expression as text. DataLayout supplies all struct offsets and array strides.
struct WorkgroupConstants : PassInfoMixin<WorkgroupConstants> {
 static bool indices(Type* type, Type* value, uint64_t offset,
                     const DataLayout& dl, IRBuilder<NoFolder>& b,
                     SmallVectorImpl<Value*>& path) {
  if (!offset && type == value) return true;
  if (!type->isSized()) return false;
  auto size = dl.getTypeAllocSize(type);
  if (size.isScalable() || offset >= size.getFixedValue()) return false;
  if (auto* structure = dyn_cast<StructType>(type)) {
   const StructLayout* layout = dl.getStructLayout(structure);
   for (unsigned i=0;i<structure->getNumElements();++i) {
    uint64_t field = layout->getElementOffset(i);
    if (field > offset) break;
    auto saved = path.size(); path.push_back(b.getInt32(i));
    if (indices(structure->getElementType(i),value,offset-field,dl,b,path)) return true;
    path.resize(saved);
   }
  } else if (auto* array = dyn_cast<ArrayType>(type)) {
   auto stride = dl.getTypeAllocSize(array->getElementType());
   if (stride.isScalable() || !stride.getFixedValue()) return false;
   uint64_t index=offset/stride.getFixedValue();
   if (index >= array->getNumElements()) return false;
   path.push_back(b.getInt64(index));
   if (indices(array->getElementType(),value,offset%stride.getFixedValue(),dl,b,path)) return true;
   path.pop_back();
  } else if (auto* vector = dyn_cast<FixedVectorType>(type)) {
   auto stride = dl.getTypeStoreSize(vector->getElementType());
   if (stride.isScalable() || !stride.getFixedValue()) return false;
   uint64_t index=offset/stride.getFixedValue();
   if (index >= vector->getNumElements()) return false;
   path.push_back(b.getInt64(index));
   if (indices(vector->getElementType(),value,offset%stride.getFixedValue(),dl,b,path)) return true;
   path.pop_back();
  }
  return false;
 }

 PreservedAnalyses run(Function& f, FunctionAnalysisManager&) {
  const DataLayout& dl=f.getParent()->getDataLayout();
  bool changed=false;
  for (auto& bb:f) for (auto& i:bb) {
   Value* pointer=nullptr; Type* value=nullptr; unsigned operand=0;
   if (auto* load=dyn_cast<LoadInst>(&i)) {
    pointer=load->getPointerOperand();value=load->getType();
   } else if (auto* store=dyn_cast<StoreInst>(&i)) {
    pointer=store->getPointerOperand();value=store->getValueOperand()->getType();operand=1;
   }
   if (!pointer || pointer->getType()->getPointerAddressSpace()!=3) continue;
   APInt offset(dl.getIndexSizeInBits(3),0);
   auto* global=dyn_cast<GlobalVariable>(pointer->stripAndAccumulateConstantOffsets(dl,offset,true));
   if (!global || global->getAddressSpace()!=3 || offset.isNegative() || offset.getActiveBits()>63) continue;
   IRBuilder<NoFolder> b(&i);
   SmallVector<Value*,8> path;path.push_back(b.getInt64(0));
   if (!indices(global->getValueType(),value,offset.getZExtValue(),dl,b,path)) continue;
   Value* typed=b.CreateInBoundsGEP(global->getValueType(),global,path,"flmsl.wg.constant");
   i.setOperand(operand,typed);changed=true;
  }
  return changed ? PreservedAnalyses::none() : PreservedAnalyses::all();
 }
};

// C++ for OpenCL does not use AIR's aggregate-return ABI for a depth
// comparison result. Source helpers expose the scalar; AIR returns {float,i8}
// and field zero is the scalar. Only these measured declarations are lowered.
struct DepthComparisonResults : PassInfoMixin<DepthComparisonResults> {
 PreservedAnalyses run(Module& module, ModuleAnalysisManager&) {
  SmallVector<Function*,4> work;
  for (Function& function:module) {
   StringRef name=function.getName();
   if (name=="air.sample_compare_depth_cube.f32" || name=="air.sample_compare_depth_cube_grad.f32" ||
       name=="air.sample_compare_depth_2d_array.f32" || name=="air.sample_compare_depth_2d_array_grad.f32" || name=="air.sample_compare_depth_cube_array.f32") {
    if (function.isDeclaration() && function.getReturnType()->isFloatTy()) work.push_back(&function);
   }
  }
  for (Function* function:work) {
   SmallVector<CallInst*,8> calls;
   for (User* user:function->users()) {
    auto* call=dyn_cast<CallInst>(user);
    if (!call || call->getCalledFunction()!=function || call->isMustTailCall())
     report_fatal_error("sample_compare: unsupported intrinsic use while lowering the measured AIR result");
    calls.push_back(call);
   }
   std::string name=function->getName().str();
   function->setName(name+".flmsl.scalar");
   auto& context=module.getContext();
   Type* result=StructType::get(context,{Type::getFloatTy(context),Type::getInt8Ty(context)});
   FunctionType* type=FunctionType::get(result,function->getFunctionType()->params(),false);
   Function* replacement=Function::Create(type,function->getLinkage(),name,&module);
   replacement->setCallingConv(function->getCallingConv());
   replacement->setDSOLocal(function->isDSOLocal());
   for (CallInst* call:calls) {
    IRBuilder<> builder(call);
    SmallVector<Value*,12> args(call->args());
    auto* pair=builder.CreateCall(replacement,args,"depth.comparison.result");
    pair->setCallingConv(call->getCallingConv());
    pair->setDebugLoc(call->getDebugLoc());
    Value* scalar=builder.CreateExtractValue(pair,0,"depth.comparison.value");
    call->replaceAllUsesWith(scalar);call->eraseFromParent();
   }
   function->eraseFromParent();
  }
  return work.empty() ? PreservedAnalyses::all() : PreservedAnalyses::none();
 }
};

}  // namespace

extern "C" LLVM_ATTRIBUTE_WEAK PassPluginLibraryInfo llvmGetPassPluginInfo() {
	return { LLVM_PLUGIN_API_VERSION, "flmsl", "0.2", [](PassBuilder& pb) {
        pb.registerPipelineParsingCallback([](StringRef name, ModulePassManager& mpm, ArrayRef<PassBuilder::PipelineElement>) {
            if (name != "flmsl-depth-comparison-results") return false;
            mpm.addPass(DepthComparisonResults());return true;
        });
		pb.registerPipelineParsingCallback([](StringRef name, FunctionPassManager& fpm, ArrayRef<PassBuilder::PipelineElement>) {
			if (name == "flmsl-infer-as") {
				fpm.addPass(InferAddressSpacesPass(4));
				return true;
			}
			if (name == "flmsl-wg-constants") {
                fpm.addPass(WorkgroupConstants());
                return true;
            }
			if (name == "flmsl-ptr-offsets") {
				fpm.addPass(PtrOffsets());
				return true;
			}
			return false;
		});
	} };
}
