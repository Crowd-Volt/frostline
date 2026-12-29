import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import org.jetbrains.compose.resources.stringResource
import tally.compose.generated.resources.Res
import tally.compose.generated.resources.add
import tally.compose.generated.resources.title

@Composable
fun Screen() {
    var count by remember { mutableIntStateOf(0) }
    MaterialTheme {
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.fillMaxSize(), Arrangement.spacedBy(24.dp, Alignment.CenterVertically), Alignment.CenterHorizontally) {
                Text(stringResource(Res.string.title), style = MaterialTheme.typography.titleLarge)
                Text("Counted $count", style = MaterialTheme.typography.headlineMedium)
                Button(onClick = { count++ }) { Text(stringResource(Res.string.add)) }
            }
        }
    }
}
