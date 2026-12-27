// The same shelf in React Native: its fetch goes through URLSession, so nothing of the app knows about a fake.
import { registerRootComponent } from "expo"
import { useCallback, useEffect, useState } from "react"
import { ActivityIndicator, FlatList, Pressable, StyleSheet, Text, View } from "react-native"

type Item = { id: number; name: string }
type Phase = { kind: "loading" } | { kind: "there"; items: Item[] } | { kind: "failed"; why: string }

function Shelf() {
  const [phase, setPhase] = useState<Phase>({ kind: "loading" })
  const load = useCallback(async () => {
    setPhase({ kind: "loading" })
    try {
      const response = await fetch("http://127.0.0.1:17490/list")
      if (!response.ok) throw new Error(`The server answered ${response.status}.`)
      setPhase({ kind: "there", items: (await response.json()).items })
    } catch (error) {
      setPhase({ kind: "failed", why: (error as Error).message })
    }
  }, [])
  useEffect(() => void load(), [load])
  return (
    <View style={styles.page}>
      <Text style={styles.title} accessibilityRole="header">Shelf</Text>
      {phase.kind === "loading" && (
        <View style={styles.middle}><ActivityIndicator size="large" /><Text style={styles.note}>Loading your shelf</Text></View>
      )}
      {phase.kind === "there" && (
        <FlatList data={phase.items} keyExtractor={item => String(item.id)} renderItem={({ item }) => <Text style={styles.row}>{item.name}</Text>}
          ListEmptyComponent={<Text style={[styles.note, styles.empty]}>Nothing here yet</Text>} />
      )}
      {phase.kind === "failed" && (
        <View style={styles.middle}>
          <Text style={styles.heading}>Your shelf did not load</Text>
          <Text style={styles.note}>{phase.why}</Text>
          <Pressable accessibilityRole="button" onPress={load}><Text style={styles.button}>Try again</Text></Pressable>
        </View>
      )}
    </View>
  )
}

const styles = StyleSheet.create({
  page: { flex: 1, backgroundColor: "white", paddingTop: 72 },
  title: { fontSize: 34, fontWeight: "700", paddingHorizontal: 20, paddingBottom: 12 },
  row: { fontSize: 17, paddingHorizontal: 20, paddingVertical: 14 },
  middle: { flex: 1, alignItems: "center", justifyContent: "center", gap: 10, paddingHorizontal: 32 },
  heading: { fontSize: 20, fontWeight: "600" },
  note: { fontSize: 15, color: "#666", textAlign: "center" },
  empty: { marginTop: 200 },
  button: { fontSize: 17, color: "#0a60ff", padding: 12 },
})

registerRootComponent(Shelf)
