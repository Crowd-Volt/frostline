// A pass for clang (-fpass-plugin=truth.so). Metal's true is 1 in every lane of a vector. clang makes comparisons of vectors as OpenCL has them, where
// it is -1, so `float4(a < b)` was -1. It runs on what clang writes, before anything else changes it: later an `sext` can be a program's own arithmetic.
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/PatternMatch.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Passes/PassPlugin.h"

using namespace llvm;
using namespace llvm::PatternMatch;

namespace {
// clang writes `mask ? a : b` as (b & ~wide) | (a & wide), where wide is the sign of each lane of the mask, spread over all its bits
bool chooses(SExtInst* wide) {
	if (!wide->hasNUses(2)) return false;
	User *first = nullptr, *second = nullptr;
	for (User* user : wide->users()) {
		if (match(user, m_Not(m_Specific(wide)))) {
			if (!user->hasOneUse()) return false;
			second = *user->user_begin();
		} else first = user;
	}
	return first && second && match(first, m_OneUse(m_And(m_Value(), m_Value()))) && match(second, m_OneUse(m_And(m_Value(), m_Value())))
		&& *first->user_begin() == *second->user_begin() && match(*first->user_begin(), m_Or(m_Value(), m_Value()));
}

struct TruthIsOne : PassInfoMixin<TruthIsOne> {
	static bool isRequired() { return true; }
	PreservedAnalyses run(Module& module, ModuleAnalysisManager&) {
		SmallVector<SExtInst*, 16> found;
		for (Function& function : module)
			for (Instruction& i : instructions(function))
				if (auto* wide = dyn_cast<SExtInst>(&i); wide && wide->getSrcTy()->isVectorTy() && wide->getSrcTy()->isIntOrIntVectorTy(1)) found.push_back(wide);
		for (SExtInst* wide : found) {
			auto* sign = dyn_cast<ICmpInst>(wide->getOperand(0));
			if (sign && sign->getPredicate() == ICmpInst::ICMP_SLT && match(sign->getOperand(1), m_Zero()) && chooses(wide)) {
				sign->setPredicate(ICmpInst::ICMP_NE);   // all bits are needed here, of every lane that is true
				continue;
			}
			auto* one = CastInst::Create(Instruction::ZExt, wide->getOperand(0), wide->getType(), "", wide->getIterator());
			one->takeName(wide);
			wide->replaceAllUsesWith(one);
			wide->eraseFromParent();
		}
		return found.empty() ? PreservedAnalyses::all() : PreservedAnalyses::none();
	}
};
}

extern "C" LLVM_ATTRIBUTE_WEAK PassPluginLibraryInfo llvmGetPassPluginInfo() {
	return {LLVM_PLUGIN_API_VERSION, "truth", "1", [](PassBuilder& builder) {
		builder.registerPipelineStartEPCallback([](ModulePassManager& passes, OptimizationLevel) { passes.addPass(TruthIsOne()); });
	}};
}
