/** Counts, and says it in words */
class Tally {
    var count = 0
        private set

    fun add() {
        count += 1
    }

    fun words(): String = when (count) {
        0 -> "Kotlin has counted nothing yet"
        1 -> "Kotlin counted once"
        else -> "Kotlin counted $count times"
    }
}

/** What each system says of itself */
expect fun system(): String
