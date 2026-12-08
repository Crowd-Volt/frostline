// Command gocx counts what canon/ci/port_loc.py --ledgers records for Go files (R2 SIZE, R4 STATE-STRING).
//
// It reads file paths on stdin and prints one line per file:
//
//	F <path> <decisions> <state string fields> <map[string]any>
//
// and one line per function of cyclomatic complexity over 15:
//
//	f <path> <Recv.Func> <cc>
//
// Decisions are if, for, range, a case or select case that is not default, && and ||. A function's cc is its decisions plus 1.
// A file that does not parse prints "E <path>".
package main

import (
	"bufio"
	"fmt"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
)

var stateNames = map[string]bool{"State": true, "Status": true, "Phase": true, "Kind": true, "Mode": true, "Verdict": true, "Outcome": true}

func decisions(n ast.Node) int {
	c := 0
	ast.Inspect(n, func(x ast.Node) bool {
		switch v := x.(type) {
		case *ast.IfStmt, *ast.ForStmt, *ast.RangeStmt:
			c++
		case *ast.CaseClause:
			if v.List != nil {
				c++
			}
		case *ast.CommClause:
			if v.Comm != nil {
				c++
			}
		case *ast.BinaryExpr:
			if v.Op == token.LAND || v.Op == token.LOR {
				c++
			}
		}
		return true
	})
	return c
}

func isIdent(e ast.Expr, name string) bool {
	id, ok := e.(*ast.Ident)
	return ok && id.Name == name
}

func isAny(e ast.Expr) bool {
	if iface, ok := e.(*ast.InterfaceType); ok {
		return len(iface.Methods.List) == 0
	}
	return isIdent(e, "any")
}

func funcName(fd *ast.FuncDecl) string {
	if fd.Recv == nil || len(fd.Recv.List) == 0 {
		return fd.Name.Name
	}
	t := fd.Recv.List[0].Type
	for {
		switch v := t.(type) {
		case *ast.StarExpr:
			t = v.X
			continue
		case *ast.IndexExpr:
			t = v.X
			continue
		case *ast.IndexListExpr:
			t = v.X
			continue
		case *ast.Ident:
			return v.Name + "." + fd.Name.Name
		}
		return fd.Name.Name
	}
}

// countFile prints the F line and the f lines of one file.
func countFile(out *bufio.Writer, path string) {
	f, err := parser.ParseFile(token.NewFileSet(), path, nil, parser.SkipObjectResolution)
	if err != nil {
		fmt.Fprintf(out, "E\t%s\n", path)
		return
	}
	total, fields, maps := 0, 0, 0
	seen := map[string]int{}
	for _, d := range f.Decls {
		fd, ok := d.(*ast.FuncDecl)
		if !ok || fd.Body == nil {
			continue
		}
		c := decisions(fd.Body)
		total += c
		if c+1 > 15 {
			name := funcName(fd)
			if seen[name]++; seen[name] > 1 {
				name = fmt.Sprintf("%s#%d", name, seen[name])
			}
			fmt.Fprintf(out, "f\t%s\t%s\t%d\n", path, name, c+1)
		}
	}
	ast.Inspect(f, func(x ast.Node) bool {
		switch v := x.(type) {
		case *ast.StructType:
			for _, field := range v.Fields.List {
				for _, name := range field.Names {
					if isIdent(field.Type, "string") && stateNames[name.Name] {
						fields++
					}
				}
			}
		case *ast.MapType:
			if isIdent(v.Key, "string") && isAny(v.Value) {
				maps++
			}
		}
		return true
	})
	fmt.Fprintf(out, "F\t%s\t%d\t%d\t%d\n", path, total, fields, maps)
}

func main() {
	out := bufio.NewWriter(os.Stdout)
	defer out.Flush()
	sc := bufio.NewScanner(os.Stdin)
	for sc.Scan() {
		countFile(out, sc.Text())
	}
}
