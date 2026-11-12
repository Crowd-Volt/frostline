"""Read the published .dia with Clang's own public C API, including source locations."""
import ctypes as c
class String(c.Structure):_fields_=[('data',c.c_void_p),('flags',c.c_uint)]
class Location(c.Structure):_fields_=[('ptrs',c.c_void_p*2),('data',c.c_uint)]
def read(path):
 lib=c.CDLL('libclang-19.so.19')
 signatures={'clang_loadDiagnostics':([c.c_char_p,c.POINTER(c.c_uint),c.POINTER(String)],c.c_void_p),'clang_getNumDiagnosticsInSet':([c.c_void_p],c.c_uint),'clang_getDiagnosticInSet':([c.c_void_p,c.c_uint],c.c_void_p),'clang_getDiagnosticSpelling':([c.c_void_p],String),'clang_getCString':([String],c.c_char_p),'clang_disposeString':([String],None),'clang_getDiagnosticLocation':([c.c_void_p],Location),'clang_getSpellingLocation':([Location,c.POINTER(c.c_void_p),c.POINTER(c.c_uint),c.POINTER(c.c_uint),c.POINTER(c.c_uint)],None),'clang_getFileName':([c.c_void_p],String),'clang_getDiagnosticSeverity':([c.c_void_p],c.c_uint),'clang_disposeDiagnosticSet':([c.c_void_p],None)}
 for name,(args,result) in signatures.items():f=getattr(lib,name);f.argtypes=args;f.restype=result
 def text(value):
  value_text=lib.clang_getCString(value);result=value_text.decode() if value_text else '';lib.clang_disposeString(value);return result
 error=c.c_uint();message=String();diagnostics=lib.clang_loadDiagnostics(str(path).encode(),c.byref(error),c.byref(message))
 if error.value:raise ValueError(text(message))
 rows=[]
 try:
  for i in range(lib.clang_getNumDiagnosticsInSet(diagnostics)):
   diagnostic=lib.clang_getDiagnosticInSet(diagnostics,i);file=c.c_void_p();line=c.c_uint();column=c.c_uint();offset=c.c_uint()
   lib.clang_getSpellingLocation(lib.clang_getDiagnosticLocation(diagnostic),c.byref(file),c.byref(line),c.byref(column),c.byref(offset))
   rows.append(dict(message=text(lib.clang_getDiagnosticSpelling(diagnostic)),file=text(lib.clang_getFileName(file)) if file.value else None,line=line.value,column=column.value,severity=lib.clang_getDiagnosticSeverity(diagnostic)))
 finally:lib.clang_disposeDiagnosticSet(diagnostics)
 return rows
