/** How many words TEXT has */
fun counted(text: String): Int = text.split(Regex("\\s+")).count { it.isNotEmpty() }

fun inWords(text: String): String = counted(text).let { if (it == 1) "Kotlin found 1 word" else "Kotlin found $it words" }
