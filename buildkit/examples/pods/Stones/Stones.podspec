Pod::Spec.new do |s|
  s.name = 'Stones'
  s.version = '1.0.0'
  s.summary = 'A pod in Swift and Objective-C with a resource bundle and a script of its own'
  s.homepage = 'https://example.com'
  s.license = 'GPL-3.0'
  s.author = 'Example'
  s.source = { git: '' }
  s.ios.deployment_target = '15.0'
  s.swift_version = '5.0'
  s.source_files = 'Classes/**/*.{h,m,swift}'
  s.resource_bundles = { 'Stones' => ['Resources/*.json'] }
  s.script_phase = { name: 'Count the stones', execution_position: :before_compile, script: <<~SH, output_files: ['$(DERIVED_FILE_DIR)/counted'] }
    set -o pipefail
    grep -c name "$PODS_TARGET_SRCROOT/Resources/stones.json" | cut -c1-9 > "$DERIVED_FILE_DIR/counted"
  SH
end
