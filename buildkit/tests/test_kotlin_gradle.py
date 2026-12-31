"""swb/kotlin/flb.init.gradle: what flb adds to a project's own Gradle"""
import re

from support import ROOT, unittest

SCRIPT = ROOT / 'swb/kotlin/flb.init.gradle'


class Script(unittest.TestCase):
    """flb.init.gradle runs in a real Gradle alone. These are the places where its order, or what it leaves out, was learned from a build that went wrong."""
    def order(self, *words):
        text, places = SCRIPT.read_text(), []
        for one in words:
            self.assertEqual(text.count(one), 1, one)
            places.append(text.index(one))
        self.assertEqual(places, sorted(places), words)

    def test_the_real_machine_is_written_down_before_java_is_told_another(self):
        """The library of sqlite-jdbc, in Room's code generator, looks for a file of the machine that os.arch names"""
        self.order("System.setProperty('org.sqlite.osinfo.architecture', System.getProperty('os.arch'))", "System.setProperty('os.arch', 'amd64')")

    def test_a_project_that_flb_only_asks_is_not_refused(self):
        """Kotlin's plugin has a task of the same name when Gradle does not run in a script phase; `podspec` of a pod stopped at it"""
        self.order("if (System.getenv('FLB_KOTLIN_ASK') == '1') {", "if (!System.getenv('TARGET_BUILD_DIR')) return", 'def stop = {', "hasPlugin('co.touchlab.skie')", 'project.tasks.findByName(name) != null')

    def test_only_a_module_in_the_run_can_stop_it(self):
        """A repository can have a module with SKIE or cinterop that this app does not use"""
        text = SCRIPT.read_text()
        self.assertEqual(text.count('GradleException('), 2)             # the one in stop(), and a program that failed
        self.assertEqual(len(re.findall(r'^ +stop\(', text, re.M)), 5)
        self.assertIn('graph.allTasks.any { it.project == project && it.name == taskName }', text)

    def test_a_pods_own_task_waits_for_ours(self):
        self.assertIn("project.tasks.named('syncFramework').configure { it.enabled = false; it.dependsOn = [name] }", SCRIPT.read_text())

    def test_the_older_place_of_composes_resources_is_asked_of_every_source_set(self):
        """as syncComposeResourcesForIos does, and not when the project turned that off"""
        self.order("hasPlugin('org.jetbrains.compose')", "findProperty('compose.ios.resources.sync')", 'allKotlinSourceSets.each { older.from(it.resources.sourceDirectories) }', 'older: older.files')


if __name__ == '__main__':
    unittest.main()
