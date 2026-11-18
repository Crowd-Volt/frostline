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
#include "llvm/IR/CFG.h"
#include "llvm/Support/ErrorHandling.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/NoFolder.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/IntrinsicInst.h"
#include <functional>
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

// Resource wrappers are source-language conveniences, not addressable Vulkan
// objects. Inline their by-value helpers before SROA sees the entry wrappers.
// In particular this includes depth types and records nesting resources.
struct ResourceHelpers : PassInfoMixin<ResourceHelpers> {
 static bool containsResource(Type* type, SmallPtrSetImpl<Type*>& seen) {
  if (!seen.insert(type).second) return false;
  if (auto* record=dyn_cast<StructType>(type)) {
   StringRef name=record->getName();
   if (name.contains("metal::texture") || name.contains("metal::depth") || name.contains("metal::sampler")) return true;
   if (!record->isOpaque()) for (Type* field:record->elements())
    if (containsResource(field,seen)) return true;
  } else if (auto* array=dyn_cast<ArrayType>(type)) return containsResource(array->getElementType(),seen);
  return false;
 }
 PreservedAnalyses run(Module& module, ModuleAnalysisManager&) {
  SmallVector<Function*,16> work;
  SmallPtrSet<Function*,16> marked;
  for (Function& function:module) {
   if (function.isDeclaration() || function.getName().starts_with("__flmsl_")) continue;
   bool resource=false;
   SmallPtrSet<Type*,16> seen;
   // lab 3 v131: any by-value aggregate, not only one holding a resource. A struct passed by value to a helper that stays
   // out of line is copied through memory (a memcpy into a byte array SROA cannot split), which Iridium refuses as a
   // reinterpreted local (DemoApp's venue-pack look: lookKept(LookOut s, ...) with the stage-in struct).
   for (Argument& argument:function.args()) if (argument.hasByValAttr())
    resource |= containsResource(argument.getParamByValType(),seen) || argument.getParamByValType()->isAggregateType();
   if (!resource) continue;
   if (marked.insert(&function).second) work.push_back(&function);
  }
  // lab 3 v131: a resource record passed by reference. A helper that takes a pointer to a local record holding a
  // texture or sampler (DemoApp's globe effect: `const GlobeTextures& t` into computeTile / shadeSurface / skyColor)
  // reads the handles back from memory; out of line, the sampler's provenance is lost (the null-sampler fallback, then
  // Iridium refuses "sampler phi" and "pointer comparison"). Such callees inline too: a pointer operand that leads to an
  // alloca of a resource record, or to an argument already found to carry one, marks the callee (to a fixed point).
  {
   SmallPtrSet<Argument*,16> carriers;
   auto carries=[&](Value* value)->bool {
    SmallPtrSet<Value*,8> visited;
    while (value && visited.insert(value).second) {
     value=value->stripPointerCasts();
     if (auto* gep=dyn_cast<GEPOperator>(value)) {value=gep->getPointerOperand();continue;}
     if (auto* slot=dyn_cast<AllocaInst>(value)) {SmallPtrSet<Type*,16> types; return containsResource(slot->getAllocatedType(),types);}
     if (auto* argument=dyn_cast<Argument>(value)) {
      if (carriers.count(argument)) return true;
      SmallPtrSet<Type*,16> types;
      return argument->hasByValAttr() && containsResource(argument->getParamByValType(),types);
     }
     return false;
    }
    return false;
   };
   for (bool grew=true;grew;) {
    grew=false;
    for (Function& caller:module) for (BasicBlock& block:caller) for (Instruction& instruction:block) {
     auto* call=dyn_cast<CallBase>(&instruction);
     Function* callee=call ? call->getCalledFunction() : nullptr;
     if (!callee || callee->isDeclaration()) continue;
     for (unsigned k=0;k<call->arg_size() && k<callee->arg_size();++k) {
      Argument* parameter=callee->getArg(k);
      if (!call->getArgOperand(k)->getType()->isPointerTy() || parameter->hasByValAttr() || carriers.count(parameter)) continue;
      if (!carries(call->getArgOperand(k))) continue;
      carriers.insert(parameter); grew=true;
      if (marked.insert(callee).second) work.push_back(callee);
     }
    }
   }
  }
  // Keep the complete caller chain through the source entry implementation
  // inline. Otherwise a second ABI boundary can reintroduce integer copies.
  // Entries without a resource-helper call retain their previous optimization.
  for (size_t i=0;i<work.size();++i) {
   Function* function=work[i];
   function->removeFnAttr(Attribute::NoInline);
   function->removeFnAttr(Attribute::OptimizeNone);
   function->addFnAttr(Attribute::AlwaysInline);
   if (function->getName().starts_with("__flmsl_")) continue;
   for (User* user:function->users()) if (auto* call=dyn_cast<CallBase>(user))
    if (call->getCalledFunction()==function && marked.insert(call->getFunction()).second) work.push_back(call->getFunction());
  }
  return work.empty() ? PreservedAnalyses::all() : PreservedAnalyses::none();
 }
};

// A non-inlinable helper must not hide loss of descriptor provenance. This is
// diagnostic-only: legacy shaders keep compiling, and literal constexpr states
// retain their released encoding. Indirect reachability is conservative.
struct ResourceAudit : PassInfoMixin<ResourceAudit> {
 enum Reason { Integer=1, NullFallback=2, ByValueRecord=4 };
 static Value* nullTest(Value* condition) {
  auto* compare=dyn_cast<ICmpInst>(condition);
  if (!compare || !compare->isEquality()) return nullptr;
  for (unsigned i=0;i<2;++i) if (isa<ConstantPointerNull>(compare->getOperand(i))) {
   Value* other=compare->getOperand(1-i);
   if (other->getType()->isPointerTy() && other->getType()->getPointerAddressSpace()==2) return other;
  }
  return nullptr;
 }
 static bool recordLoad(Value* pointer) {
  SmallPtrSet<Value*,8> seen;
  while (seen.insert(pointer).second) {
   pointer=pointer->stripPointerCasts();
   if (auto* gep=dyn_cast<GEPOperator>(pointer)) {pointer=gep->getPointerOperand();continue;}
   if (auto* arg=dyn_cast<Argument>(pointer);arg && arg->hasByValAttr()) {
    SmallPtrSet<Type*,16> types;
    return ResourceHelpers::containsResource(arg->getParamByValType(),types);
   }
   return false;
  }
  return false;
 }
 static unsigned inspect(Value* value, bool sampler, SmallPtrSetImpl<Value*>& seen) {
  if (!seen.insert(value).second) return 0;
  if (auto* op=dyn_cast<Operator>(value)) {
   if (op->getOpcode()==Instruction::IntToPtr) {
    auto* word=dyn_cast<ConstantInt>(op->getOperand(0));
    return sampler && word && word->getBitWidth()==64 ? 0 : Integer;
   }
   if (op->getOpcode()==Instruction::BitCast || op->getOpcode()==Instruction::AddrSpaceCast ||
       op->getOpcode()==Instruction::GetElementPtr) return inspect(op->getOperand(0),sampler,seen);
  }
  if (auto* select=dyn_cast<SelectInst>(value)) {
   Value* raw=sampler ? nullTest(select->getCondition()) : nullptr;
   unsigned reason=raw && (select->getTrueValue()==raw || select->getFalseValue()==raw) ? NullFallback : 0;
   return reason | inspect(select->getTrueValue(),sampler,seen) | inspect(select->getFalseValue(),sampler,seen);
  }
  if (auto* phi=dyn_cast<PHINode>(value)) {
   unsigned reason=0;
   for (Value* in:phi->incoming_values()) reason |= inspect(in,sampler,seen);
   if (sampler) for (BasicBlock* block:phi->blocks()) {
    SmallVector<BasicBlock*,4> guards{block};
    for (BasicBlock* predecessor:predecessors(block)) guards.push_back(predecessor);
    for (BasicBlock* guard:guards) if (auto* branch=dyn_cast<BranchInst>(guard->getTerminator());branch && branch->isConditional())
     if (Value* raw=nullTest(branch->getCondition())) for (Value* in:phi->incoming_values())
      if (raw==in) reason |= NullFallback;
   }
   return reason;
  }
  if (auto* load=dyn_cast<LoadInst>(value)) return recordLoad(load->getPointerOperand()) ? ByValueRecord : 0;
  return 0;
 }
 static Function* callee(CallBase& call) {return dyn_cast<Function>(call.getCalledOperand()->stripPointerCasts());}
 PreservedAnalyses run(Module& module, ModuleAnalysisManager&) {
  SmallVector<Function*,16> addressTaken;
  for (Function& function:module) if (!function.isDeclaration() && function.hasAddressTaken()) addressTaken.push_back(&function);
  for (StringRef stage:{"air.vertex","air.fragment","air.kernel"}) if (NamedMDNode* entries=module.getNamedMetadata(stage))
   for (MDNode* entry:entries->operands()) {
    if (!entry || !entry->getNumOperands()) continue;
    auto* metadata=dyn_cast_or_null<ValueAsMetadata>(entry->getOperand(0).get());
    auto* root=metadata ? dyn_cast<Function>(metadata->getValue()->stripPointerCasts()) : nullptr;
    if (!root) continue;
    SmallVector<Function*,16> work{root};SmallPtrSet<Function*,16> seen;seen.insert(root);
    std::map<std::string,unsigned> warnings;
    for (size_t i=0;i<work.size();++i) {
     Function* function=work[i];
     for (BasicBlock& block:*function) for (Instruction& instruction:block) if (auto* call=dyn_cast<CallBase>(&instruction)) {
      Function* target=callee(*call);
      if (!target) {
       for (Function* candidate:addressTaken) if (candidate->getFunctionType()==call->getFunctionType() && seen.insert(candidate).second) work.push_back(candidate);
       continue;
      }
      if (!target->isDeclaration() && seen.insert(target).second) work.push_back(target);
      StringRef name=target->getName();
      if (!name.starts_with("air.") || !(name.contains("texture") || name.contains("depth") || name.contains("sampler"))) continue;
      for (Value* argument:call->args()) {
       if (!argument->getType()->isPointerTy()) continue;
       unsigned space=argument->getType()->getPointerAddressSpace();
       if (space!=1 && space!=2) continue;
       SmallPtrSet<Value*,16> values;unsigned reason=inspect(argument,space==2,values);
       if (!reason) continue;
       std::string message="AIR call '"+name.str()+"' (helper '"+function->getName().str()+"') has unresolved "+(space==2 ? "sampler" : "texture")+" handle provenance:";
       if (reason&Integer) message+=" integer reconstruction;";
       if (reason&NullFallback) message+=" null-sampler fallback;";
       if (reason&ByValueRecord) message+=" non-inlined by-value resource record;";
       ++warnings[message];
      }
     }
    }
    for (auto& [message,count]:warnings) {
     errs()<<"flmslc: warning: entry '";errs().write_escaped(root->getName());errs()<<"': ";errs().write_escaped(message);
     errs()<<" ("<<count<<" site(s); indirect callees are conservative). Library emission continues.\n";
    }
   }
  return PreservedAnalyses::all();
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
   if (name=="air.sample_compare_depth_2d.f32" || name=="air.sample_compare_depth_cube.f32" || name=="air.sample_compare_depth_cube_grad.f32" ||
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

// lab 3 v131: SROA can leave a byte-array local ([N x i8]) that holds several typed fields and is read across them (a
// <4 x float> load over a float, a float and an i32: DemoApp's venue-pack look fragments). Vulkan's logical SPIR-V has no
// byte-addressed private memory, so Iridium refused ("store reinterprets a local object"). When every access is a
// constant-offset, 4-byte aligned load or store of 32-bit scalars or vectors, the local becomes [N/4 x i32]: each store
// writes its words (bitcast), each load reads and bitcasts them back. SROA afterwards usually removes the array.
struct WordLocals : PassInfoMixin<WordLocals> {
 static bool wordType(Type* t, unsigned& words, Type*& elem) {
  if (auto* v=dyn_cast<FixedVectorType>(t)) {elem=v->getElementType(); words=v->getNumElements(); return elem->isFloatTy() || elem->isIntegerTy(32);}
  elem=t; words=1; return t->isFloatTy() || t->isIntegerTy(32);
 }
 PreservedAnalyses run(Function& f, FunctionAnalysisManager&) {
  if (f.isDeclaration()) return PreservedAnalyses::all();
  const DataLayout& dl=f.getParent()->getDataLayout();
  SmallVector<AllocaInst*,8> cands;
  for (Instruction& i:f.getEntryBlock()) if (auto* a=dyn_cast<AllocaInst>(&i)) {
   auto* at=dyn_cast<ArrayType>(a->getAllocatedType());
   if (at && at->getElementType()->isIntegerTy(8) && at->getNumElements()%4==0 && at->getNumElements() && !a->isArrayAllocation()) cands.push_back(a);
  }
  bool changed=false;
  for (AllocaInst* a:cands) {
   struct Acc { Instruction* inst; uint64_t off; };
   SmallVector<Acc,16> accs; SmallVector<Instruction*,8> geps, markers; bool ok=true;
   std::function<void(Value*,uint64_t)> walk=[&](Value* p,uint64_t base) {
    for (User* u:p->users()) {
     if (!ok) return;
     unsigned w; Type* e;
     if (auto* g=dyn_cast<GetElementPtrInst>(u)) {
      APInt o(dl.getIndexTypeSizeInBits(g->getType()),0);
      if (g->getPointerOperand()!=p || !g->accumulateConstantOffset(dl,o) || o.isNegative()) {ok=false;return;}
      geps.push_back(g); walk(g,base+o.getZExtValue());
     } else if (auto* l=dyn_cast<LoadInst>(u)) {
      if (l->isVolatile() || !wordType(l->getType(),w,e) || base%4) {ok=false;return;}
      accs.push_back({l,base});
     } else if (auto* s=dyn_cast<StoreInst>(u)) {
      if (s->isVolatile() || s->getPointerOperand()!=p || !wordType(s->getValueOperand()->getType(),w,e) || base%4) {ok=false;return;}
      accs.push_back({s,base});
     } else if (auto* ii=dyn_cast<IntrinsicInst>(u); ii && ii->isLifetimeStartOrEnd()) markers.push_back(ii);
     else {ok=false;return;}
    }
   };
   walk(a,0);
   uint64_t n=cast<ArrayType>(a->getAllocatedType())->getNumElements()/4;
   for (auto& c:accs) {unsigned w; Type* e; Type* t=isa<LoadInst>(c.inst)?c.inst->getType():cast<StoreInst>(c.inst)->getValueOperand()->getType(); wordType(t,w,e); if (c.off/4+w>n) ok=false;}
   if (!ok || accs.empty()) continue;
   Type* i32=Type::getInt32Ty(f.getContext());
   IRBuilder<> eb(a);
   AllocaInst* words=eb.CreateAlloca(ArrayType::get(i32,n),nullptr,a->getName()+".words");
   words->setAlignment(a->getAlign());
   auto slot=[&](IRBuilder<>& b,uint64_t k){return b.CreateInBoundsGEP(words->getAllocatedType(),words,{b.getInt32(0),b.getInt32((uint32_t)k)});};
   for (auto& c:accs) {
    IRBuilder<> b(c.inst); unsigned w; Type* e;
    if (auto* s=dyn_cast<StoreInst>(c.inst)) {
     Value* v=s->getValueOperand(); wordType(v->getType(),w,e);
     for (unsigned j=0;j<w;++j) {Value* x=v->getType()->isVectorTy()?b.CreateExtractElement(v,(uint64_t)j):v; if (!x->getType()->isIntegerTy(32)) x=b.CreateBitCast(x,i32); b.CreateStore(x,slot(b,c.off/4+j));}
     s->eraseFromParent();
    } else {
     auto* l=cast<LoadInst>(c.inst); wordType(l->getType(),w,e);
     Value* r=l->getType()->isVectorTy()?(Value*)PoisonValue::get(l->getType()):nullptr;
     for (unsigned j=0;j<w;++j) {Value* x=b.CreateLoad(i32,slot(b,c.off/4+j)); if (!e->isIntegerTy(32)) x=b.CreateBitCast(x,e); r=r?b.CreateInsertElement(r,x,(uint64_t)j):x;}
     l->replaceAllUsesWith(r); l->eraseFromParent();
    }
   }
   for (auto* m:markers) m->eraseFromParent();
   for (auto it=geps.rbegin();it!=geps.rend();++it) if ((*it)->use_empty()) (*it)->eraseFromParent();
   if (a->use_empty()) a->eraseFromParent();
   changed=true;
  }
  return changed?PreservedAnalyses::none():PreservedAnalyses::all();
 }
};

extern "C" LLVM_ATTRIBUTE_WEAK PassPluginLibraryInfo llvmGetPassPluginInfo() {
	return { LLVM_PLUGIN_API_VERSION, "flmsl", "0.2", [](PassBuilder& pb) {
        pb.registerPipelineParsingCallback([](StringRef name, ModulePassManager& mpm, ArrayRef<PassBuilder::PipelineElement>) {
            if (name == "flmsl-resource-helpers") {mpm.addPass(ResourceHelpers());return true;}
            if (name == "flmsl-resource-audit") {mpm.addPass(ResourceAudit());return true;}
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
			if (name == "flmsl-word-locals") {   // lab 3 v131
				fpm.addPass(WordLocals());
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
