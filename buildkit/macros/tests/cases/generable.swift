// expect: pass
import FoundationModels

@available(iOS 26.0, *)
@Generable(description: "A trip")
struct Trip {
    @Guide(description: "Where it goes")
    var place: String
    @Guide(description: "How long", .range(1...14))
    var days: Int
    var notes: [String]?
    var kind: Kind
}

@available(iOS 26.0, *)
@Generable
enum Kind {
    case rail
    case road(distance: Int)
}

@available(iOS 26.0, *)
func trip(_ content: GeneratedContent) throws -> (Trip, GenerationSchema) { (try Trip(content), Trip.generationSchema) }
