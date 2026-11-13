#!/usr/bin/env python3
"""Regenerate the keyword inventory from pinned upstream Clang 19.1.1 tables.
Inputs are TokenKinds.def and OpenCLImageTypes.def from llvmorg-19.1.1.
No network access or Apple files are needed by the generator.
"""
import argparse,json,re,subprocess
from pathlib import Path
def generate(tokens,images,clang='clang-19'):
 words=set()
 for line in tokens.splitlines():
  match=re.match(r'^[A-Z_0-9]+\(\s*(?:"(\w+)"|(\w+))',line)
  if match:words.add(match[1] or match[2])
 for name in re.findall(r'^IMAGE_READ_TYPE\((\w+),',images,re.M):words.add(name+'_t')
 words=sorted(words)
 source='\n'.join('ID_'+str(i)+' __is_identifier('+word+')' for i,word in enumerate(words))
 def classify(flags):
  result=subprocess.run([clang,'-E','-P',*flags,'-'],input=source,capture_output=True,text=True,check=True)
  return {words[int(i)]:int(value) for i,value in re.findall(r'ID_(\d+) (\d)',result.stdout)}
 base=classify(['-x','c++','-std=c++17','-nostdinc'])
 ocl=classify(['-x','clcpp','-cl-std=clc++2021','-target','spir64','-cl-no-stdinc'])
 ms=classify(['-x','clcpp','-cl-std=clc++2021','-target','spir64','-cl-no-stdinc','-fms-extensions'])
 reserved={'constant':'MSL 4.2','kernel':'MSL 5.1','private':'MSL 1.5 / C++17 class access','half':'MSL 2.1 scalar type'}
 return dict(source='llvmorg-19.1.1 clang/Basic/TokenKinds.def and OpenCLImageTypes.def; compared with __is_identifier in C++17, OpenCL C++2021 and MS-extension modes',
  opencl=sorted(w for w in words if base[w] and not ocl[w] and w not in reserved),
  ms_extensions=sorted({w for w in words if ocl[w] and not ms[w] and w not in reserved}|{'__identifier'}),
  metal_reserved=reserved,unsupported=['__identifier'])
if __name__=='__main__':
 parser=argparse.ArgumentParser();parser.add_argument('tokens',type=Path);parser.add_argument('images',type=Path);args=parser.parse_args()
 print(json.dumps(generate(args.tokens.read_text(),args.images.read_text()),indent=2))
