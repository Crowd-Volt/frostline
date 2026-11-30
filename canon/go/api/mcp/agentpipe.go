package mcp

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"sync"
)

// PumpAgent copies the agent's request lines to the box, rewriting the ones that name a file here and answering the ones that
// run here (rn, forward); answerHere writes this end's own whole lines to the agent.
func PumpAgent(ctx context.Context, server *Server, in io.Reader, box io.Writer, answerHere func([]byte) error) error {
	reader := bufio.NewReaderSize(in, 64<<10)
	for {
		line, refused, readErr := ReadClientRequest(reader)
		if err := answerHere(refused); err != nil {
			return err
		}
		if len(line) > 0 {
			forward, answer, err := server.ClientRequest(ctx, line)
			if err != nil {
				return fmt.Errorf("rewrite an MCP request: %w", err)
			}
			if err := answerHere(answer); err != nil {
				return err
			}
			if len(forward) > 0 {
				if _, err := box.Write(forward); err != nil {
					return fmt.Errorf("send an MCP request: %w", err)
				}
			}
		}
		if errors.Is(readErr, io.EOF) {
			return nil
		}
		if readErr != nil {
			return fmt.Errorf("read the MCP client: %w", readErr)
		}
	}
}

// AgentOutput is the agent's stdout. The box's answers arrive in pieces and this end answers some requests itself, so only
// whole lines are written: one end's answer never lands inside the other's. Observe, when set, sees each whole line the box
// sent before it is written.
type AgentOutput struct {
	W       io.Writer
	Observe func(line []byte)
	partial []byte
	mu      sync.Mutex
}

// Write takes a piece of the box's output.
func (o *AgentOutput) Write(b []byte) (int, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	o.partial = append(o.partial, b...)
	if end := bytes.LastIndexByte(o.partial, '\n') + 1; end > 0 {
		if o.Observe != nil {
			for _, line := range bytes.Split(o.partial[:end-1], []byte{'\n'}) {
				o.Observe(line)
			}
		}
		if _, err := o.W.Write(o.partial[:end]); err != nil {
			return 0, fmt.Errorf("write to the MCP client: %w", err)
		}
		o.partial = append(o.partial[:0], o.partial[end:]...)
	}
	return len(b), nil
}

// Answer writes this end's own whole lines.
func (o *AgentOutput) Answer(lines []byte) error {
	o.mu.Lock()
	defer o.mu.Unlock()
	if _, err := o.W.Write(lines); err != nil {
		return fmt.Errorf("write to the MCP client: %w", err)
	}
	return nil
}

// Flush writes what is left of the box's last line.
func (o *AgentOutput) Flush() {
	o.mu.Lock()
	defer o.mu.Unlock()
	_, _ = o.W.Write(o.partial)
	o.partial = nil
}
