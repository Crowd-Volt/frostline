package fls1

// FormGroups are the groups form 1 does not have.
//
// The stream has two forms. Form 1 is what every reader knows. A reader that asks for form 2 (`frostline scene --form 2`,
// Viewer.Form) gets the same messages, and for things form 1 can only name in GUnsupported it gets the value as well. The
// plain word is then written with a plus: the value is there, and a viewer that cannot draw it still knows that something is
// missing. A word without a plus means what it always did: no value. The plus words:
//
//	+contents           GContents is empty and GWaits names the picture, which is on its way: draw it as GContents once it is there
//	+contentsSmall      GContents is empty and GWaits names a picture that stands in: what the layer shows, one pixel a point,
//	                    or the picture its place showed last, up to two seconds ago. Not what the device shows: good while
//	                    it moves, not at rest, and a viewer that counts what it draws right does not count this
//	+contentsTransform  GContentsTransform moves the contents inside the node
//	+meshTransform      GMesh warps the node and what is under it
//	+filters            GFilters is empty and GFilters2 has every filter, with the numbers of this picture when a modifier moves them
//	+overrides          a portal lays values over the copy it draws: the entry `portalOverrides` of GFilters2, each parameter a
//	                    key path with `_` for the dot (backgroundColor has five numbers)
//	+backdrop           GBackdrop has the flag BackdropOff: it takes nothing of what lies below
//	+shape              an SDF element whose shape is a picture: GContents is an A8 of distances and GSDF `contents` has the
//	                    distance in points of its 0 (`zero`) and of its 255 (`one`), below 0 inside
//	+anim-keypath       an animation of this node has a key path form 1 does not name, as Core Animation spells it
//	+anim-value         an animation of this node has a value form 1 does not carry: up to 20 numbers, or for meshTransform the
//	                    numbers of a GMesh (nx, ny, then the pairs)
//
// A reader of form 2 also keeps to this: the group mask has more than 32 bits; a message comes before the pictures it names;
// a picture that was dropped comes again when it is named again. The records around the messages are service/verbs/input.Scene's.
const FormGroups uint64 = 1<<GWaits | 1<<GMesh | 1<<GFilters2 | 1<<GContentsTransform
