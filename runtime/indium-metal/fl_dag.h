// The text of -[MTLDevice newLibraryWithDAG:functions:error:], a private call of Metal: function graphs, the same thing as an
// MTLStitchedLibraryDescriptor, written down. MetalPerformanceShaders builds its array kernels with it. Plain C++: FLIndiumMetal.mm
// includes it, canon/stack/runtimes/tests/test_metal_dag.py compiles and runs it on the host.
//
//   DAGS {
//   prefix {
//   ALWAYS_INLINE;
//   NODE(a) : FUNCTION(setup), INPUT(0), INPUT(1);
//   OUTPUT(b) : FUNCTION(value), NODE(a);
//   }
//   }
//
// Each statement is a call of one of the functions, its arguments the graph's own (INPUT) or another statement's result (NODE). OUTPUT is
// the one whose result the graph returns; a graph without one returns nothing. That is all the text that was seen (iOS 26.5), so
// anything else is refused with its place, not guessed at.
#pragma once

#include <cstdint>
#include <map>
#include <string>
#include <utility>
#include <vector>

struct fl_dag_node {
    std::string name, function;
    std::vector<int64_t> arguments;   // a node's index, or -1 - n for the graph's argument n: as Indium::StitchedNode has them
};
struct fl_dag_graph {
    std::string name;
    std::vector<fl_dag_node> nodes;
    int64_t output = -1;
};

class fl_dag_reader {
public:
    explicit fl_dag_reader(const std::string& text) : _text(text) {}

    // "", or what is wrong and where
    std::string read(std::vector<fl_dag_graph>& graphs) {
        graphs.clear();
        if (!word("DAGS") || !mark('{')) return wrong("DAGS {");
        while (!mark('}')) {
            fl_dag_graph graph;
            graph.name = name();
            if (graph.name.empty() || !mark('{')) return wrong("a graph's name and {");
            std::string error = body(graph);
            if (!error.empty()) return graph.name + ": " + error;
            graphs.push_back(std::move(graph));
        }
        space();
        return _at == _text.size() ? "" : wrong("the end");
    }

private:
    const std::string& _text;
    size_t _at = 0;

    std::string body(fl_dag_graph& graph) {
        std::map<std::string, int64_t> index;
        std::vector<std::vector<std::pair<size_t, std::string>>> named;   // per node: argument K is the node of that name
        while (!mark('}')) {
            if (word("ALWAYS_INLINE")) { if (!mark(';')) return wrong(";"); continue; }
            const bool output = word("OUTPUT");
            fl_dag_node node;
            if (!output && !word("NODE")) return wrong("NODE, OUTPUT, ALWAYS_INLINE or }");
            if (!argument(node.name) || !mark(':') || !word("FUNCTION") || !argument(node.function)) return wrong("(name) : FUNCTION(name)");
            named.emplace_back();
            while (mark(',')) {
                std::string of;
                if (word("INPUT")) {
                    if (!argument(of) || of.size() > 4 || of.find_first_not_of("0123456789") != std::string::npos) return wrong("INPUT(number)");
                    node.arguments.push_back(-1 - int64_t(std::stoi(of)));
                } else if (word("NODE")) {
                    if (!argument(of)) return wrong("NODE(name)");
                    named.back().emplace_back(node.arguments.size(), of);
                    node.arguments.push_back(0);
                } else return wrong("INPUT or NODE");
            }
            if (!mark(';')) return wrong(";");
            if (!index.emplace(node.name, int64_t(graph.nodes.size())).second) return "two nodes are called " + node.name;
            if (output && graph.output >= 0) return "it has two outputs";
            if (output) graph.output = int64_t(graph.nodes.size());
            graph.nodes.push_back(std::move(node));
        }
        for (size_t i = 0; i < named.size(); ++i) for (auto& [k, of]: named[i]) {
            auto found = index.find(of);
            if (found == index.end()) return "there is no node " + of;
            graph.nodes[i].arguments[k] = found->second;
        }
        return "";
    }

    static bool part(char c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '.' || c == '$'; }
    void space() { while (_at < _text.size() && (_text[_at] == ' ' || _text[_at] == '\n' || _text[_at] == '\t' || _text[_at] == '\r')) ++_at; }
    bool mark(char c) {
        space();
        if (_at >= _text.size() || _text[_at] != c) return false;
        ++_at;
        return true;
    }
    std::string name() {
        space();
        const size_t from = _at;
        while (_at < _text.size() && part(_text[_at])) ++_at;
        return _text.substr(from, _at - from);
    }
    bool word(const char* wanted) {
        const size_t from = _at;
        if (name() == wanted) return true;
        _at = from;
        return false;
    }
    bool argument(std::string& out) { return mark('(') && !(out = name()).empty() && mark(')'); }
    std::string wrong(const char* wanted) const {
        return std::string("expected ") + wanted + " at character " + std::to_string(_at) + ", there is \"" + _text.substr(_at < _text.size() ? _at : _text.size(), 40) + "\"";
    }
};
