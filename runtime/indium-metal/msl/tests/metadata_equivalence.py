"""Compare IR after removing only buffer-member metadata and unreachable metadata nodes."""
import json,re,subprocess,sys

def canonical_ir(text):
    nodes={int(m[1]):m[2] for m in re.finditer(r'^!(\d+) = (.*)$',text,re.M)}
    identifiers={};definitions={}
    def visit(match):
        original=int(match[1])
        if original not in identifiers:
            index=len(identifiers);identifiers[original]=index
            body=nodes[original]
            if '!"air.buffer"' in body:
                body=re.sub(r'!"air.struct_type_info", !\d+, ', '', body)
            definitions[index]=re.sub(r'!(\d+)',visit,body)
        return '!'+str(identifiers[original])
    lines=[]
    for line in text.splitlines():
        if re.match(r'^; ModuleID =',line) or re.match(r'^!\d+ =',line):continue
        lines.append(re.sub(r'!(\d+)',visit,line))
    return '\n'.join(lines)+'\n'+'\n'.join('!'+str(i)+' = '+definitions[i] for i in sorted(definitions))

if __name__=='__main__':
    before=subprocess.check_output(['llvm-dis-19',sys.argv[1],'-o','-'],text=True)
    after=subprocess.check_output(['llvm-dis-19',sys.argv[2],'-o','-'],text=True)
    same=canonical_ir(before)==canonical_ir(after)
    print(json.dumps({'only_buffer_member_metadata_differs':same}))
    raise SystemExit(0 if same else 1)
