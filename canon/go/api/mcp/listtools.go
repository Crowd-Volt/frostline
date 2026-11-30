package mcp

import (
	"crypto/sha256"
	"encoding/hex"

	"frostline/cli/codemode"
)

// ListToolsReport is `frostline mcp --list-tools`: how big each tool is, and a digest of the whole schema, for a kit release.
func ListToolsReport(surface *codemode.Surface, version string) string {
	report := codemode.NewObject()
	report.SetBool("ok", true)
	report.SetString("cmd", "mcp --list-tools")
	sizes := codemode.NewObject()
	total := 0
	names := surface.MCPToolNames()
	for _, name := range names {
		size := len(surface.MCPToolJSON(name, codemode.JSONStyle{Compact: true}))
		sizes.SetInt(name, int64(size))
		total += size
	}
	digest := sha256.Sum256([]byte(surface.MCPToolsJSON(codemode.JSONStyle{Compact: true, ASCII: true, SortKeys: true})))
	report.SetInt("count", int64(len(names)))
	report.SetInt("bytes", int64(total))
	report.SetInt("instructions_bytes", int64(len(Instructions)))
	report.SetString("schema_sha256", hex.EncodeToString(digest[:]))
	report.SetString("server", version)
	report.SetRecord("tools", sizes)
	return report.JSON(codemode.JSONStyle{Compact: true})
}
