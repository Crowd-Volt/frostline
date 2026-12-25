"""runtime/indium-metal/fl_dag.h reads the text of newLibraryWithDAG:functions:error:, with which MetalPerformanceShaders builds its array
kernels: which function each node calls, with what, in the order of the text, and what a graph returns. What it does not know it refuses,
with its place. Compiled and run on the host."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / 'runtime/indium-metal/fl_dag.h'

PROGRAM = r'''
#include <cstdio>
#include <iterator>
#include <iostream>
#include "fl_dag.h"
int main() {
    std::string text((std::istreambuf_iterator<char>(std::cin)), std::istreambuf_iterator<char>());
    std::vector<fl_dag_graph> graphs;
    std::string wrong = fl_dag_reader(text).read(graphs);
    if (!wrong.empty()) { std::printf("refused: %s\n", wrong.c_str()); return 0; }
    for (auto& g: graphs) {
        std::printf("%s returns %lld\n", g.name.c_str(), (long long)g.output);
        for (auto& n: g.nodes) { std::printf(" %s", n.function.c_str()); for (auto a: n.arguments) std::printf(" %lld", (long long)a); std::printf("\n"); }
    }
}
'''
NODES = '''NODE(Node_0) : FUNCTION(setup), INPUT(0), INPUT(13);
NODE(Node_1) : FUNCTION(read_f), INPUT(1), NODE(Node_0);
OUTPUT(Node_value) : FUNCTION(value_f), NODE(Node_1), NODE(Node_0);
'''


class MetalDag(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dir = Path(tempfile.mkdtemp(prefix='metal-dag-'))
        cls.addClassCleanup(shutil.rmtree, cls.dir, True)
        (cls.dir / 't.cpp').write_text(PROGRAM)
        compiler = next(c for c in ('clang++-19', 'clang++', 'g++') if shutil.which(c))
        subprocess.run([compiler, '-std=c++17', '-Wall', '-Werror', '-I', HEADER.parent, '-o', cls.dir / 't', cls.dir / 't.cpp'], check=True)

    def read(self, text: str) -> str:
        return subprocess.run([self.dir / 't'], input=text, capture_output=True, text=True, check=True, timeout=20).stdout

    def test_graphs(self) -> None:
        text = 'DAGS {\nprefix_f {\nALWAYS_INLINE;\n' + NODES + '}\npostfix {\nNODE(w) : FUNCTION(write), NODE(v), INPUT(2);\nNODE(v) : FUNCTION(make);\n}\n}\n'
        self.assertEqual(self.read(text), 'prefix_f returns 2\n setup -1 -14\n read_f -2 0\n value_f 1 0\n'
                                          'postfix returns -1\n write 1 -3\n make\n')
        self.assertEqual(self.read('DAGS{}'), '')

    def test_what_it_does_not_know_is_refused(self) -> None:
        def graph(body: str) -> str:
            return 'DAGS {\ng {\n' + body + '}\n}\n'
        for text, says in ((graph('NEVER_INLINE;\n'), 'g: expected NODE, OUTPUT, ALWAYS_INLINE or } at character 11, there is "NEVER_INLINE;'),
                           (graph('NODE(a) : FUNCTION(f), CONSTANT(1);\n'), 'expected INPUT or NODE'),
                           (graph('NODE(a) : FUNCTION(f), INPUT(x);\n'), 'expected INPUT(number)'),
                           (graph('NODE(a) : FUNCTION(f), INPUT(99999999999);\n'), 'expected INPUT(number)'),
                           (graph('NODE(a) : FUNCTION(f), NODE(b);\n'), 'there is no node b'),
                           (graph('NODE(a) : FUNCTION(f);\nNODE(a) : FUNCTION(f);\n'), 'two nodes are called a'),
                           (graph('OUTPUT(a) : FUNCTION(f);\nOUTPUT(b) : FUNCTION(f);\n'), 'it has two outputs'),
                           (graph('NODE(a) : FUNCTION(f)\n'), 'expected ;'),
                           (graph(NODES) + 'more', 'expected the end'),
                           (graph(NODES)[:-3], 'expected a graph\'s name and {'), ('', 'expected DAGS {'), ('graph {}', 'expected DAGS {')):
            with self.subTest(says):
                said = self.read(text)
                self.assertTrue(said.startswith('refused: '), said)
                self.assertIn(says, said)

    def test_no_text_makes_it_run_on(self) -> None:
        """Every beginning of a right text, and the text with each character left out: an answer each time"""
        whole = 'DAGS {\ng {\nALWAYS_INLINE;\n' + NODES + '}\n}\n'
        for at in range(len(whole)):
            self.read(whole[:at])
            self.read(whole[:at] + whole[at + 1:])


if __name__ == '__main__':
    unittest.main()
