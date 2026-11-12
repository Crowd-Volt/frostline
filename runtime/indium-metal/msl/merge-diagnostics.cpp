// SPDX-License-Identifier: 0BSD
// Clang serialized diagnostics v2, using upstream LLVM's bitstream API.
// Record layout: llvmorg-19.1.1 clang/include/clang/Frontend/SerializedDiagnostics.h
// and clang/lib/Frontend/SerializedDiagnosticPrinter.cpp. No Apple format code.
#include "llvm/ADT/SmallVector.h"
#include "llvm/Bitstream/BitstreamReader.h"
#include "llvm/Bitstream/BitstreamWriter.h"
#include "llvm/Support/MemoryBuffer.h"
#include "llvm/Support/Error.h"
#include "llvm/Support/raw_ostream.h"
#include <map>
#include <stdexcept>
#include <string>
using namespace llvm;
static void fail(Error error) { throw std::runtime_error(toString(std::move(error))); }
class Merger {
  SmallVector<char, 0> bytes;
  BitstreamWriter writer;
  uint64_t nextFile=1,nextFlag=1;
  std::map<uint64_t,uint64_t> files,flags;
  uint64_t mapped(std::map<uint64_t,uint64_t> &map,uint64_t id,uint64_t &next) {
    if (!id) return 0;
    auto found=map.find(id);if(found!=map.end())return found->second;
    return map[id]=next++;
  }
  void record(unsigned code,SmallVector<uint64_t,64> &values,StringRef blob,unsigned block) {
    if(block==8) {if(code!=1 || values.size()!=1 || values[0]!=2)throw std::runtime_error("unsupported diagnostic version");return;}
    auto file=[&](unsigned i){values[i]=mapped(files,values[i],nextFile);};
    const unsigned required[] = {0,0,8,8,2,2,4,9};
    if(code>=8 || values.size()<required[code])throw std::runtime_error("truncated diagnostic record");
    switch(code) {
    case 2:file(1);values[6]=mapped(flags,values[6],nextFlag);break;
    case 3:case 7:file(0);file(4);break;
    case 4:values[0]=mapped(flags,values[0],nextFlag);break;
    case 5:break;
    case 6:file(0);break;
    default:throw std::runtime_error("unsupported diagnostic record");
    }
    const bool hasBlob=code==2 || code==4 || code==5 || code==6 || code==7;
    auto abbrev=std::make_shared<BitCodeAbbrev>();abbrev->Add(BitCodeAbbrevOp(code));
    for(unsigned i=0;i<values.size();++i)abbrev->Add(BitCodeAbbrevOp(BitCodeAbbrevOp::VBR,6));
    if(hasBlob)abbrev->Add(BitCodeAbbrevOp(BitCodeAbbrevOp::Blob));
    unsigned id=writer.EmitAbbrev(abbrev);SmallVector<uint64_t,64> withCode;withCode.push_back(code);withCode.append(values);
    if(hasBlob)writer.EmitRecordWithBlob(id,withCode,blob);else writer.EmitRecordWithAbbrev(id,withCode);
  }
  void block(BitstreamCursor &cursor,unsigned id) {
    if(auto e=cursor.EnterSubBlock(id))fail(std::move(e));
    if(id!=8 && id!=9)throw std::runtime_error("unsupported diagnostic block");
    if(id==9)writer.EnterSubblock(id,16);
    while(!cursor.AtEndOfStream()) {
      auto entry=cursor.advance();if(!entry)fail(entry.takeError());
      if(entry->Kind==BitstreamEntry::EndBlock) {if(id==9)writer.ExitBlock();return;}
      if(entry->Kind==BitstreamEntry::SubBlock) {block(cursor,entry->ID);continue;}
      if(entry->Kind!=BitstreamEntry::Record)throw std::runtime_error("invalid diagnostic entry");
      SmallVector<uint64_t,64> values;StringRef blob;auto code=cursor.readRecord(entry->ID,values,&blob);if(!code)fail(code.takeError());
      record(*code,values,blob,id);
    }
    throw std::runtime_error("unterminated diagnostic block");
  }
public:
  Merger():writer(bytes) {
    for(char c:StringRef("DIAG"))writer.Emit((unsigned char)c,8);
    writer.EnterSubblock(8,3);auto abbrev=std::make_shared<BitCodeAbbrev>();abbrev->Add(BitCodeAbbrevOp(1));abbrev->Add(BitCodeAbbrevOp(BitCodeAbbrevOp::VBR,6));unsigned id=writer.EmitAbbrev(abbrev);SmallVector<uint64_t,2> version{1,2};writer.EmitRecordWithAbbrev(id,version);writer.ExitBlock();
  }
  void add(StringRef path) {
    files.clear();flags.clear();auto buffer=MemoryBuffer::getFile(path);if(!buffer)throw std::runtime_error(buffer.getError().message());
    auto text=(*buffer)->getBuffer();if(!text.starts_with("DIAG"))throw std::runtime_error("invalid diagnostic signature");
    BitstreamCursor cursor(text.drop_front(4));std::optional<BitstreamBlockInfo> info;
    while(!cursor.AtEndOfStream()) {
      auto entry=cursor.advance();if(!entry)fail(entry.takeError());
      if(entry->Kind!=BitstreamEntry::SubBlock)throw std::runtime_error("invalid diagnostic root");
      if(entry->ID==bitc::BLOCKINFO_BLOCK_ID) {
        auto result=cursor.ReadBlockInfoBlock();if(!result)fail(result.takeError());info=std::move(*result);if(!info)throw std::runtime_error("invalid block info");cursor.setBlockInfo(&*info);
      } else block(cursor,entry->ID);
    }
  }
  void write(StringRef path) {std::error_code error;raw_fd_ostream output(path,error);if(error)throw std::runtime_error(error.message());output.write(bytes.data(),bytes.size());}
};
int main(int argc,char **argv) {
  if(argc<3)return 2;
  try {Merger merger;for(int i=2;i<argc;++i)merger.add(argv[i]);merger.write(argv[1]);}
  catch(const std::exception &error){errs()<<"diagnostic merge: "<<error.what()<<"\n";return 1;}
}
