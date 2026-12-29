// flscnbuild IN OUT: make SceneKit files on a phone, with SceneKit's own writer. onphone.py runs it, scnassets.py writes IN.
//
// IN/job.json: {"items": [{"kind": "collada", "description": "0.json", "folder": "files/sub", "output": "0.dae"},
//                         {"kind": "scene", "input": "files/a.scn", "output": "1.scn"},
//                         {"kind": "particles", "input": "files/b.scnp", "output": "2.scnp", "prefix": "art.scnassets"}]}
// Files are named from IN, outputs from OUT.
//   collada:   a description that collada.py wrote (format flscn-3), Y up already. Every count, length, index and reference in it is checked first: a wrong one is refused with its
//              name and never becomes zeros. The scene is saved under a .dae name: SceneKit then writes its compiled form, the one that Xcode's scntool writes. Images are named
//              from the folder of the .dae and stay files of their own.
//   scene:     a .scn is decoded with secure coding and a fixed list of classes, and written again, as Xcode's tool does. The data is decoded, not the address loaded: so the paths
//              of images stay as the file has them.
//   particles: an archived SCNParticleSystem, decoded in the same way and archived again. The path of its image begins at the folder's name then, as Xcode writes it.
// For each item a line "ok OUTPUT animations=[ids]" or "error OUTPUT: reason". Exit 0 when all are made, 65 when one is not, 64 for a wrong call.
@import Foundation;
@import SceneKit;
@import QuartzCore;
@import UIKit;

@interface SCNNode (FLIdentifier)
- (void)setIdentifier:(NSString *)identifier;
@end
@interface SCNGeometry (FLIdentifier)
- (void)setIdentifier:(NSString *)identifier;
@end
@interface SCNMaterial (FLIdentifier)
- (void)setIdentifier:(NSString *)identifier;
@end
@interface SCNLight (FLIdentifier)
- (void)setIdentifier:(NSString *)identifier;
@end
@interface SCNCamera (FLIdentifier)
- (void)setIdentifier:(NSString *)identifier;
@end

static NSString *IN, *OUT;               // the two folders of the call
static NSString *given(NSString *name) { return [IN stringByAppendingPathComponent:name]; }
static NSString *written(NSString *name) { return [OUT stringByAppendingPathComponent:name]; }

@interface FLBad : NSException
@end
@implementation FLBad
@end
static void bad(NSString *fmt, ...) NS_FORMAT_FUNCTION(1, 2);
static void bad(NSString *fmt, ...) {
  va_list ap; va_start(ap, fmt);
  NSString *s = [[NSString alloc] initWithFormat:fmt arguments:ap];
  va_end(ap);
  @throw [FLBad exceptionWithName:@"bad description" reason:s userInfo:nil];
}

static NSDictionary *FLDict(id o, NSString *what) { if (![o isKindOfClass:[NSDictionary class]]) bad(@"%@ is not an object", what); return o; }
static NSArray *FLList(id o, NSString *what) { if (![o isKindOfClass:[NSArray class]]) bad(@"%@ is not a list", what); return o; }
static NSString *FLStr(id o, NSString *what) { if (![o isKindOfClass:[NSString class]]) bad(@"%@ is not a string", what); return o; }
static double FLNum(id o, NSString *what) {
  if (![o isKindOfClass:[NSNumber class]] || !isfinite([o doubleValue])) bad(@"%@ is not a finite number", what);
  return [o doubleValue];
}
static NSInteger FLInt(id o, NSString *what, NSInteger lo, NSInteger hi) {
  double v = FLNum(o, what);
  if (v != floor(v) || v < lo || v > hi) bad(@"%@ = %g is outside %ld..%ld", what, v, (long)lo, (long)hi);
  return (NSInteger)v;
}
static NSData *B64(id s, NSUInteger want, NSString *what) {
  NSData *d = [[NSData alloc] initWithBase64EncodedString:FLStr(s, what) options:0];
  if (!d) bad(@"%@ is not base64", what);
  if (d.length != want) bad(@"%@ has %lu bytes, %lu expected", what, (unsigned long)d.length, (unsigned long)want);
  return d;
}
static void finite(NSData *d, NSString *what) {
  const float *f = d.bytes;
  for (NSUInteger i = 0; i < d.length / 4; i++) if (!isfinite(f[i])) bad(@"%@ holds a non-finite value", what);
}

// collada.py matrices: 16 floats row-major for column vectors. SCNMatrix4 is the transpose (row vectors).
static SCNMatrix4 M4f(const float *v) {
  SCNMatrix4 m;
  m.m11 = v[0]; m.m21 = v[1]; m.m31 = v[2]; m.m41 = v[3];
  m.m12 = v[4]; m.m22 = v[5]; m.m32 = v[6]; m.m42 = v[7];
  m.m13 = v[8]; m.m23 = v[9]; m.m33 = v[10]; m.m43 = v[11];
  m.m14 = v[12]; m.m24 = v[13]; m.m34 = v[14]; m.m44 = v[15];
  return m;
}
static SCNMatrix4 M4(id a, NSString *what) {
  NSArray *l = FLList(a, what);
  if (l.count != 16) bad(@"%@ has %lu numbers, not 16", what, (unsigned long)l.count);
  float v[16]; for (int i = 0; i < 16; i++) v[i] = (float)FLNum(l[i], what);
  return M4f(v);
}
static UIColor *Color(id c, NSString *what) {
  NSArray *l = FLList(c, what);
  if (l.count != 4) bad(@"%@ needs 4 components", what);
  return [UIColor colorWithRed:FLNum(l[0], what) green:FLNum(l[1], what) blue:FLNum(l[2], what) alpha:FLNum(l[3], what)];
}
static SCNWrapMode Wrap(NSString *s) {
  if ([s isEqual:@"clamp"]) return SCNWrapModeClamp;
  if ([s isEqual:@"mirror"]) return SCNWrapModeMirror;
  if ([s isEqual:@"clampToBorder"]) return SCNWrapModeClampToBorder;
  if ([s isEqual:@"repeat"]) return SCNWrapModeRepeat;
  bad(@"wrap mode %@", s); return SCNWrapModeRepeat;
}
static SCNFilterMode Filter(NSString *s) {
  if ([s isEqual:@"none"]) return SCNFilterModeNone;
  if ([s isEqual:@"nearest"]) return SCNFilterModeNearest;
  if ([s isEqual:@"linear"]) return SCNFilterModeLinear;
  bad(@"filter mode %@", s); return SCNFilterModeLinear;
}

@interface Builder : NSObject
@property NSDictionary *d;
@property NSString *dir;
@property NSMutableDictionary<NSString *, SCNMaterial *> *materials;
@property NSMutableDictionary<NSString *, SCNNode *> *nodesById;
@property NSMutableDictionary<NSString *, NSNumber *> *vertexCounts;
@end

@implementation Builder
- (void)property:(SCNMaterialProperty *)p from:(NSDictionary *)v channels:(NSDictionary *)channels what:(NSString *)what {
  if (v[@"color"]) { p.contents = Color(v[@"color"], what); return; }
  if (v[@"float"]) { p.contents = @(FLNum(v[@"float"], what)); return; }
  NSString *rel = FLStr(v[@"image"], what);
  NSString *full = [rel isAbsolutePath] ? rel : [self.dir stringByAppendingPathComponent:rel];
  // The address of the image as it lies beside the .dae: SceneKit's writer notes it from the file on. An image that is not there keeps its name; scnassets.py looks at all paths afterwards.
  p.contents = [[NSFileManager defaultManager] fileExistsAtPath:full] ? [NSURL fileURLWithPath:full] : rel;
  p.wrapS = Wrap(v[@"wrapS"]); p.wrapT = Wrap(v[@"wrapT"]);
  p.minificationFilter = Filter(v[@"minFilter"]); p.magnificationFilter = Filter(v[@"magFilter"]);
  p.mipFilter = Filter(v[@"mipFilter"]); p.maxAnisotropy = FLT_MAX;
  id tc = v[@"texcoord"];
  NSNumber *ch = [tc isKindOfClass:[NSString class]] ? channels[tc] : nil;
  p.mappingChannel = ch ? FLInt(ch, what, 0, 64) : 0;
}

- (SCNMaterial *)material:(NSString *)mid channels:(NSDictionary *)channels {
  NSString *key = [NSString stringWithFormat:@"%@|%@", mid, [channels description]];
  if (self.materials[key]) return self.materials[key];
  NSDictionary *m = self.d[@"materials"][mid];
  if (!m) bad(@"material %@ is not described", mid);
  FLDict(m, mid);
  NSString *what = [@"material " stringByAppendingString:mid];
  SCNMaterial *mat = [SCNMaterial material];
  if ([m[@"name"] isKindOfClass:[NSString class]]) mat.name = m[@"name"];
  if ([m[@"id"] isKindOfClass:[NSString class]]) [mat setIdentifier:m[@"id"]];
  NSString *model = FLStr(m[@"model"], what);
  NSDictionary *models = @{@"constant": SCNLightingModelConstant, @"lambert": SCNLightingModelLambert, @"phong": SCNLightingModelPhong,
                           @"blinn": SCNLightingModelBlinn};
  if (!models[model]) bad(@"%@: lighting model %@", what, model);
  mat.lightingModelName = models[model];
  NSDictionary *props = FLDict(m[@"props"], what);
  NSDictionary *map = @{@"emission": mat.emission, @"ambient": mat.ambient, @"diffuse": mat.diffuse, @"specular": mat.specular,
                        @"reflective": mat.reflective, @"transparent": mat.transparent, @"multiply": mat.multiply,
                        @"normal": mat.normal, @"selfIllumination": mat.selfIllumination, @"metalness": mat.metalness,
                        @"roughness": mat.roughness, @"ambientOcclusion": mat.ambientOcclusion};
  for (NSString *k in props) {
    SCNMaterialProperty *p = map[k];
    if (!p) bad(@"%@: property %@", what, k);
    [self property:p from:FLDict(props[k], what) channels:channels what:[NSString stringWithFormat:@"%@.%@", what, k]];
  }
  // As Xcode writes a material whose file says nothing about ambient light: a grey of 0.2, not the diffuse colour.
  if (!props[@"ambient"]) mat.ambient.contents = [UIColor colorWithRed:0.484529 green:0.484529 blue:0.484529 alpha:1];
  if (m[@"shininess"]) mat.shininess = FLNum(m[@"shininess"], what);
  if (m[@"transparency"]) mat.transparency = FLNum(m[@"transparency"], what);
  if (m[@"reflectivity"]) mat.reflective.intensity = FLNum(m[@"reflectivity"], what);
  if (m[@"opaque"]) {
    NSString *o = FLStr(m[@"opaque"], what);
    if ([o isEqual:@"RGB_ZERO"]) mat.transparencyMode = SCNTransparencyModeRGBZero;
    else if ([o isEqual:@"A_ONE"]) mat.transparencyMode = SCNTransparencyModeAOne;
    else bad(@"%@: opaque mode %@", what, o);
  }
  if (m[@"litPerPixel"]) mat.litPerPixel = [m[@"litPerPixel"] boolValue];
  mat.locksAmbientWithDiffuse = [m[@"locksAmbientWithDiffuse"] boolValue];
  if (m[@"doubleSided"]) mat.doubleSided = [m[@"doubleSided"] boolValue];
  self.materials[key] = mat;
  return mat;
}

- (SCNGeometry *)geometry:(NSString *)gid materials:(NSArray *)refs {
  NSDictionary *g = FLDict(self.d[@"geometries"][gid] ?: [NSNull null], [@"geometry " stringByAppendingString:gid]);
  NSString *what = [@"geometry " stringByAppendingString:gid];
  NSInteger vcount = FLInt(g[@"vertex_count"], what, 1, 1 << 26);
  self.vertexCounts[gid] = @(vcount);
  NSMutableArray *sources = [NSMutableArray array];
  BOOL haveVertex = NO;
  for (NSDictionary *s in FLList(g[@"sources"], what)) {
    NSString *sem = FLStr(s[@"semantic"], what);
    NSDictionary *sems = @{@"vertex": SCNGeometrySourceSemanticVertex, @"normal": SCNGeometrySourceSemanticNormal,
                           @"texcoord": SCNGeometrySourceSemanticTexcoord, @"color": SCNGeometrySourceSemanticColor,
                           @"tangent": SCNGeometrySourceSemanticTangent, @"binormal": [NSNull null]};
    if (!sems[sem]) bad(@"%@: source semantic %@", what, sem);
    NSInteger comps = FLInt(s[@"components"], what, 1, 4);
    if (FLInt(s[@"count"], what, 0, 1 << 26) != vcount) bad(@"%@: %@ source count differs from vertex_count %ld", what, sem, (long)vcount);
    NSData *data = B64(s[@"data"], (NSUInteger)(vcount * comps * 4), [NSString stringWithFormat:@"%@ %@ data", what, sem]);
    finite(data, what);
    if ([sems[sem] isKindOfClass:[NSNull class]]) continue;   // binormals: SceneKit derives them
    haveVertex = haveVertex || [sem isEqual:@"vertex"];
    [sources addObject:[SCNGeometrySource geometrySourceWithData:data semantic:sems[sem] vectorCount:vcount floatComponents:YES
                                             componentsPerVector:comps bytesPerComponent:4 dataOffset:0 dataStride:4 * comps]];
  }
  if (!haveVertex) bad(@"%@ has no vertex source", what);
  NSMutableArray *elements = [NSMutableArray array], *mats = [NSMutableArray array];
  NSArray *els = FLList(g[@"elements"], what);
  for (NSUInteger i = 0; i < els.count; i++) {
    NSDictionary *e = FLDict(els[i], what);
    NSString *prim = FLStr(e[@"primitive"], what);
    NSInteger per = [prim isEqual:@"triangles"] ? 3 : [prim isEqual:@"lines"] ? 2 : 0;
    if (!per) bad(@"%@: primitive %@", what, prim);
    NSInteger count = FLInt(e[@"count"], what, 0, 1 << 26);
    NSData *idx = B64(e[@"indices"], (NSUInteger)(count * per * 4), [NSString stringWithFormat:@"%@ element %lu indices", what, (unsigned long)i]);
    const uint32_t *ix = idx.bytes;
    for (NSInteger k = 0; k < count * per; k++) if (ix[k] >= (uint32_t)vcount) bad(@"%@ element %lu: index %u >= %ld vertices", what, (unsigned long)i, ix[k], (long)vcount);
    [elements addObject:[SCNGeometryElement geometryElementWithData:idx primitiveType:per == 3 ? SCNGeometryPrimitiveTypeTriangles : SCNGeometryPrimitiveTypeLine
                                                    primitiveCount:count bytesPerIndex:4]];
    id ref = i < refs.count ? refs[i] : [NSNull null];
    if ([ref isKindOfClass:[NSDictionary class]]) [mats addObject:[self material:FLStr(ref[@"material"], what) channels:FLDict(ref[@"channels"], what)]];
    else if (ref == [NSNull null]) [mats addObject:[SCNMaterial material]];
    else bad(@"%@: material reference %lu", what, (unsigned long)i);
  }
  SCNGeometry *geo = [SCNGeometry geometryWithSources:sources elements:elements];
  if ([g[@"name"] isKindOfClass:[NSString class]]) geo.name = g[@"name"];
  [geo setIdentifier:gid];
  geo.materials = mats;
  return geo;
}

- (SCNNode *)node:(NSDictionary *)n path:(NSString *)path {
  FLDict(n, path);
  SCNNode *node = [SCNNode node];
  if ([n[@"name"] isKindOfClass:[NSString class]]) node.name = n[@"name"];
  if ([n[@"id"] isKindOfClass:[NSString class]]) {
    if (self.nodesById[n[@"id"]]) bad(@"node id %@ appears twice", n[@"id"]);
    [node setIdentifier:n[@"id"]]; self.nodesById[n[@"id"]] = node;
  }
  node.transform = M4(n[@"matrix"], [path stringByAppendingString:@" matrix"]);
  if (n[@"geometry"]) node.geometry = [self geometry:FLStr(n[@"geometry"], path) materials:FLList(n[@"materials"] ?: @[], path)];
  if (n[@"light"]) {
    NSString *lid = FLStr(n[@"light"], path);
    NSDictionary *l = FLDict(self.d[@"lights"][lid] ?: [NSNull null], [@"light " stringByAppendingString:lid]);
    NSString *what = [@"light " stringByAppendingString:lid];
    SCNLight *light = [SCNLight light];
    NSDictionary *types = @{@"ambient": SCNLightTypeAmbient, @"directional": SCNLightTypeDirectional, @"spot": SCNLightTypeSpot, @"omni": SCNLightTypeOmni};
    if (!types[FLStr(l[@"type"], what)]) bad(@"%@: type %@", what, l[@"type"]);
    light.type = types[l[@"type"]];
    light.color = Color(l[@"color"], what);
    if ([l[@"name"] isKindOfClass:[NSString class]]) light.name = l[@"name"];
    [light setIdentifier:lid];
    if (l[@"spotOuterAngle"]) light.spotOuterAngle = FLNum(l[@"spotOuterAngle"], what);
    if (l[@"spotInnerAngle"]) light.spotInnerAngle = FLNum(l[@"spotInnerAngle"], what);
    if (l[@"attenuationStart"]) light.attenuationStartDistance = FLNum(l[@"attenuationStart"], what);
    if (l[@"attenuationEnd"]) light.attenuationEndDistance = FLNum(l[@"attenuationEnd"], what);
    if (l[@"attenuationFalloffExponent"]) light.attenuationFalloffExponent = FLNum(l[@"attenuationFalloffExponent"], what);
    if (l[@"intensity"]) light.intensity = FLNum(l[@"intensity"], what);
    if (l[@"castsShadow"]) light.castsShadow = [l[@"castsShadow"] boolValue];
    if (l[@"shadowColor"]) light.shadowColor = Color(l[@"shadowColor"], what);
    if (l[@"shadowRadius"]) light.shadowRadius = FLNum(l[@"shadowRadius"], what);
    if (l[@"zNear"]) light.zNear = FLNum(l[@"zNear"], what);
    if (l[@"zFar"]) light.zFar = FLNum(l[@"zFar"], what);
    if (l[@"orthographicScale"]) light.orthographicScale = FLNum(l[@"orthographicScale"], what);
    if (l[@"shadowSampleCount"]) light.shadowSampleCount = FLInt(l[@"shadowSampleCount"], what, 0, 64);
    node.light = light;
  }
  if (n[@"camera"]) {
    NSString *cid = FLStr(n[@"camera"], path);
    NSDictionary *c = FLDict(self.d[@"cameras"][cid] ?: [NSNull null], [@"camera " stringByAppendingString:cid]);
    NSString *what = [@"camera " stringByAppendingString:cid];
    SCNCamera *cam = [SCNCamera camera];
    if ([c[@"name"] isKindOfClass:[NSString class]]) cam.name = c[@"name"];
    [cam setIdentifier:cid];
    if ([c[@"ortho"] boolValue]) {
      cam.usesOrthographicProjection = YES;
      if (c[@"scale"]) cam.orthographicScale = FLNum(c[@"scale"], what);
    } else if (c[@"xfov"]) {                              // as Xcode takes it when the file gives both
      cam.projectionDirection = SCNCameraProjectionDirectionHorizontal; cam.fieldOfView = FLNum(c[@"xfov"], what);
    } else if (c[@"yfov"]) {
      cam.fieldOfView = FLNum(c[@"yfov"], what);
    }
    if (c[@"znear"]) cam.zNear = FLNum(c[@"znear"], what);
    if (c[@"zfar"]) cam.zFar = FLNum(c[@"zfar"], what);
    node.camera = cam;
  }
  NSArray *kids = FLList(n[@"children"] ?: @[], path);
  for (NSUInteger i = 0; i < kids.count; i++)
    [node addChildNode:[self node:kids[i] path:[NSString stringWithFormat:@"%@/%lu", path, (unsigned long)i]]];
  return node;
}

- (void)skins:(NSArray *)pairs {
  NSMutableArray *stack = [pairs mutableCopy], *found = [NSMutableArray array];
  while (stack.count) {
    NSArray *p = stack.lastObject; [stack removeLastObject];
    NSDictionary *n = p[0]; SCNNode *sn = p[1];
    if (n[@"skin"]) [found addObject:@[n[@"skin"], sn, n]];
    NSArray *kids = n[@"children"];
    for (NSUInteger i = 0; i < kids.count; i++) [stack addObject:@[kids[i], sn.childNodes[i]]];
  }
  for (NSArray *p in found) {
    NSString *key = FLStr(p[0], @"skin key");
    NSDictionary *s = FLDict(self.d[@"skins"][key] ?: [NSNull null], [@"skin " stringByAppendingString:key]);
    NSString *what = [@"skin " stringByAppendingString:key];
    SCNNode *mesh = p[1];
    NSArray *boneIds = FLList(s[@"bones"], what), *inv = FLList(s[@"inverseBind"], what);
    if (!boneIds.count || inv.count != boneIds.count) bad(@"%@: %lu bones, %lu inverse bind matrices", what, (unsigned long)boneIds.count, (unsigned long)inv.count);
    NSMutableArray *bones = [NSMutableArray array], *invs = [NSMutableArray array];
    for (id b in boneIds) {
      SCNNode *bn = self.nodesById[FLStr(b, what)];
      if (!bn) bad(@"%@: bone %@ missing", what, b);
      [bones addObject:bn];
    }
    for (id m in inv) [invs addObject:[NSValue valueWithSCNMatrix4:M4(m, what)]];
    NSString *gid = FLStr(s[@"geometry"], what);
    // the skin must belong to the geometry of the node it is attached to: weights sized for another geometry would
    // be read past or short of this one's vertices
    id nodeGeom = ((NSDictionary *)p[2])[@"geometry"];
    if (![nodeGeom isKindOfClass:[NSString class]] || ![nodeGeom isEqual:gid])
      bad(@"%@: skin of geometry %@ is attached to a node with geometry %@", what, gid, nodeGeom);
    NSInteger count = [self.vertexCounts[gid] integerValue];
    if (!count) bad(@"%@: geometry %@ not built", what, gid);
    NSInteger k = FLInt(s[@"influences"], what, 1, 4);
    NSData *wd = B64(s[@"boneWeights"], (NSUInteger)(count * k * 4), [what stringByAppendingString:@" weights"]);
    NSData *id_ = B64(s[@"boneIndices"], (NSUInteger)(count * k * 2), [what stringByAppendingString:@" indices"]);
    finite(wd, what);
    const uint16_t *bi = id_.bytes;
    for (NSInteger i = 0; i < count * k; i++) if (bi[i] >= bones.count) bad(@"%@: bone index %u >= %lu bones", what, bi[i], (unsigned long)bones.count);
    SCNGeometrySource *w = [SCNGeometrySource geometrySourceWithData:wd semantic:SCNGeometrySourceSemanticBoneWeights
                                                         vectorCount:count floatComponents:YES componentsPerVector:k bytesPerComponent:4
                                                          dataOffset:0 dataStride:4 * k];
    SCNGeometrySource *ix = [SCNGeometrySource geometrySourceWithData:id_ semantic:SCNGeometrySourceSemanticBoneIndices
                                                          vectorCount:count floatComponents:NO componentsPerVector:k bytesPerComponent:2
                                                           dataOffset:0 dataStride:2 * k];
    SCNSkinner *sk = [SCNSkinner skinnerWithBaseGeometry:mesh.geometry bones:bones boneInverseBindTransforms:invs boneWeights:w boneIndices:ix];
    sk.baseGeometryBindTransform = M4(s[@"bindShape"], what);
    NSArray *roots = FLList(s[@"skeletons"] ?: @[], what);
    if (roots.count && self.nodesById[roots.firstObject]) sk.skeleton = self.nodesById[roots.firstObject];
    mesh.skinner = sk;
  }
}

- (NSArray *)animations:(SCNNode *)root {
  NSMutableArray *ids = [NSMutableArray array];
  for (NSDictionary *a in FLList(self.d[@"animations"] ?: @[], @"animations")) {
    NSString *aid = FLStr(FLDict(a, @"animation")[@"id"], @"animation id");
    NSString *what = [@"animation " stringByAppendingString:aid];
    double duration = FLNum(a[@"duration"], what);
    if (duration < 0) bad(@"%@: negative duration", what);
    NSMutableArray *parts = [NSMutableArray array];
    for (NSDictionary *c in FLList(a[@"channels"], what)) {
      NSString *name = FLStr(FLDict(c, what)[@"node"], what);
      if (!name.length || [name rangeOfCharacterFromSet:[NSCharacterSet characterSetWithCharactersInString:@"./"]].location != NSNotFound)
        bad(@"%@: node name \"%@\" cannot be bound", what, name);
      if (![root childNodeWithName:name recursively:YES]) bad(@"%@: no node named %@", what, name);
      NSArray *times = FLList(c[@"times"], what);
      if (!times.count) bad(@"%@: channel %@ has no keys", what, name);
      NSMutableArray *keyTimes = [NSMutableArray array];
      double prev = -1;
      for (NSUInteger i = 0; i < times.count; i++) {
        double t = FLNum(times[i], what);
        if (t < prev || t < 0 || t > duration + 1e-6) bad(@"%@: key time %g out of order or outside 0..%g", what, t, duration);
        prev = t;
        [keyTimes addObject:@(duration > 0 ? MIN(t / duration, 1.0) : 0)];
      }
      // kind "transform": 4x4 keyframes; kind "components": "translation" (3) and/or "quaternion" (x y z w) keyframes,
      // the names and types of value that Xcode's converted files have.
      NSString *kind = FLStr(c[@"kind"], what);
      NSMutableDictionary<NSString *, NSArray *> *tracks = [NSMutableDictionary dictionary];
      if ([kind isEqual:@"transform"]) {
        if (c[@"translations"] || c[@"quaternions"]) bad(@"%@: transform channel %@ has component values", what, name);
        NSData *mats = B64(c[@"matrices"], times.count * 16 * 4, [NSString stringWithFormat:@"%@ %@ matrices", what, name]);
        finite(mats, what);
        const float *f = mats.bytes; NSMutableArray *v = [NSMutableArray array];
        for (NSUInteger i = 0; i < times.count; i++) [v addObject:[NSValue valueWithSCNMatrix4:M4f(f + 16 * i)]];
        tracks[@"transform"] = v;
      } else if ([kind isEqual:@"components"]) {
        if (c[@"matrices"] || (!c[@"translations"] && !c[@"quaternions"])) bad(@"%@: components channel %@ needs translations and/or quaternions only", what, name);
        if (c[@"translations"]) {
          NSData *d = B64(c[@"translations"], times.count * 3 * 4, [NSString stringWithFormat:@"%@ %@ translations", what, name]);
          finite(d, what);
          const float *f = d.bytes; NSMutableArray *v = [NSMutableArray array];
          for (NSUInteger i = 0; i < times.count; i++) [v addObject:[NSValue valueWithSCNVector3:SCNVector3Make(f[3 * i], f[3 * i + 1], f[3 * i + 2])]];
          tracks[@"translation"] = v;
        }
        if (c[@"quaternions"]) {
          NSData *d = B64(c[@"quaternions"], times.count * 4 * 4, [NSString stringWithFormat:@"%@ %@ quaternions", what, name]);
          finite(d, what);
          const float *f = d.bytes; NSMutableArray *v = [NSMutableArray array];
          for (NSUInteger i = 0; i < times.count; i++) {
            const float *q = f + 4 * i; float n = sqrtf(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
            if (fabsf(n - 1) > 1e-3f) bad(@"%@: %@ quaternion %lu has length %g", what, name, (unsigned long)i, n);
            [v addObject:[NSValue valueWithSCNVector4:SCNVector4Make(q[0], q[1], q[2], q[3])]];
          }
          tracks[@"quaternion"] = v;
        }
      } else {
        bad(@"%@: channel %@ kind %@", what, name, kind);
      }
      for (NSString *path in @[@"transform", @"translation", @"quaternion"]) {
        if (!tracks[path]) continue;
        CAKeyframeAnimation *k = [CAKeyframeAnimation animationWithKeyPath:[NSString stringWithFormat:@"/%@.%@", name, path]];
        k.values = tracks[path]; k.keyTimes = keyTimes; k.duration = duration; k.calculationMode = kCAAnimationLinear;
        [parts addObject:k];
      }
    }
    if (!parts.count) continue;
    CAAnimationGroup *g = [CAAnimationGroup animation];
    g.animations = parts; g.duration = duration;
    [root addAnimation:g forKey:aid];
    [ids addObject:aid];
  }
  return ids;
}
@end

// SceneKit's writer may note an image with its whole path on this phone. Such a path becomes one from the item's own folder on, as Xcode writes it. scnassets.py refuses a file in which a
// path of the phone is left.
static NSString *relative_to(NSString *path, NSString *base) {
  NSArray *p = [[path stringByStandardizingPath] pathComponents], *b = [[base stringByStandardizingPath] pathComponents];
  NSUInteger i = 0;
  while (i < p.count && i < b.count && [p[i] isEqual:b[i]]) i++;
  NSMutableArray *out = [NSMutableArray array];
  for (NSUInteger k = i; k < b.count; k++) [out addObject:@".."];
  [out addObjectsFromArray:[p subarrayWithRange:NSMakeRange(i, p.count - i)]];
  return [out componentsJoinedByString:@"/"];
}
static id relativize(id o, NSString *base) {
  if ([o isKindOfClass:[NSDictionary class]]) {
    NSMutableDictionary *d = [NSMutableDictionary dictionary];
    for (id k in o) d[k] = relativize(o[k], base);
    return d;
  }
  if ([o isKindOfClass:[NSArray class]]) {
    NSMutableArray *a = [NSMutableArray array];
    for (id x in o) [a addObject:relativize(x, base)];
    return a;
  }
  if ([o isKindOfClass:[NSString class]]) {
    NSString *s = [o hasPrefix:@"file://"] ? [o substringFromIndex:7] : o;
    if ([s hasPrefix:@"/private/"] && ![IN hasPrefix:@"/private/"]) s = [s substringFromIndex:8];
    if ([s hasPrefix:[IN stringByAppendingString:@"/"]]) return relative_to(s, base);
  }
  return o;
}
static BOOL relativize_file(NSString *file, NSString *base, NSMutableArray *errs) {
  NSData *data = [NSData dataWithContentsOfFile:file];
  NSError *e = nil;
  id plist = data ? [NSPropertyListSerialization propertyListWithData:data options:NSPropertyListImmutable format:NULL error:&e] : nil;
  if (!plist) { [errs addObject:[NSString stringWithFormat:@"the written file is not a property list (%@)", e.localizedDescription]]; return NO; }
  NSData *out = [NSPropertyListSerialization dataWithPropertyList:relativize(plist, base) format:NSPropertyListBinaryFormat_v1_0 options:0 error:&e];
  if (!out || ![out writeToFile:file atomically:YES]) { [errs addObject:[NSString stringWithFormat:@"could not rewrite it (%@)", e.localizedDescription]]; return NO; }
  return YES;
}

static BOOL write_scene(SCNScene *scene, NSString *output, NSMutableArray *errs) {
  __block NSError *failure = nil;
  BOOL ok = [scene writeToURL:[NSURL fileURLWithPath:output] options:nil delegate:nil
              progressHandler:^(float progress, NSError *error, BOOL *stop) { if (error) failure = error; }];
  if (!ok || failure) { [errs addObject:[NSString stringWithFormat:@"SceneKit could not write it (%@)", failure.localizedDescription ?: @"no reason given"]]; return NO; }
  return YES;
}

static int build_collada(NSDictionary *item, NSMutableArray *errs) {
  NSData *data = [NSData dataWithContentsOfFile:given(FLStr(item[@"description"], @"description"))];
  NSDictionary *d = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
  if (![d isKindOfClass:[NSDictionary class]] || ![d[@"format"] isEqual:@"flscn-3"]) { [errs addObject:@"not a flscn-3 description"]; return 1; }
  Builder *b = [Builder new];
  b.d = d; b.dir = given(FLStr(item[@"folder"], @"folder"));
  b.materials = [NSMutableDictionary dictionary]; b.nodesById = [NSMutableDictionary dictionary]; b.vertexCounts = [NSMutableDictionary dictionary];
  for (NSString *k in @[@"geometries", @"materials", @"lights", @"cameras", @"skins"]) FLDict(d[k], k);
  SCNScene *scene = [SCNScene scene];
  NSMutableArray *pairs = [NSMutableArray array];
  NSArray *roots = FLList(d[@"nodes"], @"nodes");
  for (NSUInteger i = 0; i < roots.count; i++) {
    SCNNode *sn = [b node:roots[i] path:[NSString stringWithFormat:@"node %lu", (unsigned long)i]];
    [scene.rootNode addChildNode:sn];
    [pairs addObject:@[roots[i], sn]];
  }
  [b skins:pairs];
  NSArray *ids = [b animations:scene.rootNode];
  [scene setAttribute:@0 forKey:SCNSceneStartTimeAttributeKey];
  NSString *name = FLStr(item[@"output"], @"output"), *output = written(name);
  if (!write_scene(scene, output, errs) || !relativize_file(output, b.dir, errs)) return 1;
  SCNSceneSource *src = [SCNSceneSource sceneSourceWithURL:[NSURL fileURLWithPath:output] options:nil];
  if (![src sceneWithOptions:nil error:nil]) { [errs addObject:@"the written scene does not load back"]; return 1; }
  NSData *j = [NSJSONSerialization dataWithJSONObject:ids options:0 error:nil];
  printf("ok %s animations=%s\n", name.UTF8String, [[NSString alloc] initWithData:j encoding:NSUTF8StringEncoding].UTF8String);
  return 0;
}

// .scn inputs are keyed archives from the project: decoded with secure coding and this class set only, so a project
// file cannot make the runtime instantiate anything else (a class outside it fails the file, naming the class).
static NSSet *scene_classes(void) {
  NSMutableSet *c = [NSMutableSet set];
  for (NSString *n in @[@"SCNScene", @"SCNNode", @"SCNReferenceNode", @"SCNGeometry", @"SCNGeometrySource", @"SCNGeometryElement",
                        @"SCNGeometryTessellator", @"SCNBox", @"SCNSphere", @"SCNPlane", @"SCNFloor", @"SCNText", @"SCNShape",
                        @"SCNTube", @"SCNCylinder", @"SCNCone", @"SCNCapsule", @"SCNTorus", @"SCNPyramid", @"SCNMaterial",
                        @"SCNMaterialProperty", @"SCNLight", @"SCNCamera", @"SCNMorpher", @"SCNSkinner", @"SCNLevelOfDetail",
                        @"SCNProgram", @"SCNTechnique", @"SCNParticleSystem", @"SCNParticlePropertyController",
                        @"SCNPhysicsBody", @"SCNPhysicsShape", @"SCNPhysicsField", @"SCNPhysicsWorld",
                        @"SCNLookAtConstraint", @"SCNBillboardConstraint", @"SCNTransformConstraint", @"SCNIKConstraint",
                        @"SCNDistanceConstraint", @"SCNReplicatorConstraint", @"SCNAccelerationConstraint",
                        @"SCNSliderConstraint", @"SCNAvoidOccluderConstraint", @"SCNAnimation", @"SCNAnimationPlayer",
                        @"SCNTimingFunction", @"SCNAction", @"SCNAudioSource", @"SCNTransaction",
                        @"CAAnimation", @"CAPropertyAnimation", @"CABasicAnimation", @"CAKeyframeAnimation", @"CAAnimationGroup",
                        @"CAMediaTimingFunction", @"CASpringAnimation", @"CATransition",
                        @"NSArray", @"NSMutableArray", @"NSDictionary", @"NSMutableDictionary", @"NSSet", @"NSOrderedSet",
                        @"NSString", @"NSMutableString", @"NSNumber", @"NSValue", @"NSData", @"NSMutableData", @"NSURL",
                        @"NSNull", @"NSDate", @"NSUUID", @"UIColor", @"UIImage", @"NSAttributedString", @"UIFont",
                        @"UIBezierPath"]) {
    Class k = NSClassFromString(n);
    if (k) [c addObject:k];
  }
  return c;
}

static int build_scene(NSDictionary *item, NSMutableArray *errs) {
  NSError *e = nil;
  NSData *data = [NSData dataWithContentsOfFile:given(FLStr(item[@"input"], @"input"))];
  // Xcode's scene editor writes with an archiver of SceneKit's own, whose geometry a plain NSKeyedUnarchiver does not read ("Decoded object is not a data"). Secure coding and the list of
  // classes are the same with both.
  Class unarchiver = NSClassFromString(@"SCNKeyedUnarchiver");
  if (![unarchiver isSubclassOfClass:[NSKeyedUnarchiver class]]) unarchiver = [NSKeyedUnarchiver class];
  NSKeyedUnarchiver *u = data ? [[unarchiver alloc] initForReadingFromData:data error:&e] : nil;
  if (!u) { [errs addObject:[NSString stringWithFormat:@"not a keyed archive (%@)", e.localizedDescription ?: @"unreadable"]]; return 1; }
  u.requiresSecureCoding = YES;
  u.decodingFailurePolicy = NSDecodingFailurePolicySetErrorAndReturn;
  id obj = [u decodeObjectOfClasses:scene_classes() forKey:NSKeyedArchiveRootObjectKey];
  [u finishDecoding];
  // any decode error fails the file: the decoder returns the scene it had so far, and writing that drops nodes silently
  if (![obj isKindOfClass:[SCNScene class]] || u.error) {
    [errs addObject:[NSString stringWithFormat:@"not an SCNScene decodable with secure coding and SceneKit's classes (%@)",
                     u.error.localizedDescription ?: (obj ? NSStringFromClass([obj class]) : @"nothing decoded")]];
    return 1;
  }
  SCNScene *s = obj;
  NSString *output = written(FLStr(item[@"output"], @"output"));
  if (!write_scene(s, output, errs) || !relativize_file(output, [given(item[@"input"]) stringByDeletingLastPathComponent], errs)) return 1;
  printf("ok %s animations=[]\n", [item[@"output"] UTF8String]);
  return 0;
}

static int build_particles(NSDictionary *item, NSMutableArray *errs) {
  NSData *data = [NSData dataWithContentsOfFile:given(FLStr(item[@"input"], @"input"))];
  NSError *e = nil;
  // secure coding: only these classes may be instantiated from the project file
  NSSet *allowed = [NSSet setWithObjects:[SCNParticleSystem class], [SCNParticlePropertyController class], [SCNMaterialProperty class],
                    [CAAnimation class], [CAKeyframeAnimation class], [CABasicAnimation class], [CAAnimationGroup class], [CAMediaTimingFunction class],
                    [NSArray class], [NSDictionary class], [NSString class], [NSNumber class], [NSValue class], [NSURL class],
                    [NSData class], [UIColor class], [UIImage class], [NSNull class], nil];
  id ps = data ? [NSKeyedUnarchiver unarchivedObjectOfClasses:allowed fromData:data error:&e] : nil;
  if (![ps isKindOfClass:[SCNParticleSystem class]]) {
    [errs addObject:[NSString stringWithFormat:@"not an archived SCNParticleSystem decodable with secure coding (%@)", e.localizedDescription ?: NSStringFromClass([ps class])]];
    return 1;
  }
  SCNParticleSystem *p = ps;
  NSString *prefix = [item[@"prefix"] isKindOfClass:[NSString class]] ? item[@"prefix"] : @"";
  if (prefix.length && [p.particleImage isKindOfClass:[NSString class]] && ![p.particleImage isAbsolutePath] && ![p.particleImage hasPrefix:[prefix stringByAppendingString:@"/"]])
    p.particleImage = [prefix stringByAppendingPathComponent:p.particleImage];
  NSData *out = [NSKeyedArchiver archivedDataWithRootObject:p requiringSecureCoding:NO error:&e];
  if (!out || ![out writeToFile:written(FLStr(item[@"output"], @"output")) atomically:YES]) {
    [errs addObject:[NSString stringWithFormat:@"could not archive it (%@)", e.localizedDescription]]; return 1;
  }
  if (!relativize_file(written(item[@"output"]), [given(item[@"input"]) stringByDeletingLastPathComponent], errs)) return 1;
  printf("ok %s animations=[]\n", [item[@"output"] UTF8String]);
  return 0;
}

int main(int argc, char **argv) {
  @autoreleasepool {
    if (argc != 3) { fprintf(stderr, "usage: flscnbuild IN OUT\n"); return 64; }
    IN = @(argv[1]); OUT = @(argv[2]);
    NSData *data = [NSData dataWithContentsOfFile:given(@"job.json")];
    NSDictionary *job = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
    if (![job isKindOfClass:[NSDictionary class]] || ![job[@"items"] isKindOfClass:[NSArray class]]) { fprintf(stderr, "flscnbuild: no list of items in %s\n", argv[1]); return 64; }
    int failed = 0;
    for (NSDictionary *item in job[@"items"]) {
      NSMutableArray *errs = [NSMutableArray array];
      NSString *out = [item isKindOfClass:[NSDictionary class]] && [item[@"output"] isKindOfClass:[NSString class]] ? item[@"output"] : @"?";
      int rc;
      @try {
        NSString *kind = [item isKindOfClass:[NSDictionary class]] ? item[@"kind"] : nil;
        rc = [kind isEqual:@"collada"] ? build_collada(item, errs) : [kind isEqual:@"scene"] ? build_scene(item, errs)
             : [kind isEqual:@"particles"] ? build_particles(item, errs) : 2;
        if (rc == 2) [errs addObject:[NSString stringWithFormat:@"unknown item kind %@", kind]];
      } @catch (NSException *x) {
        rc = 1; [errs addObject:[NSString stringWithFormat:@"%@: %@", x.name, x.reason]];
      }
      if (rc) { failed++; printf("error %s: %s\n", out.UTF8String, [[errs componentsJoinedByString:@"; "] UTF8String]); }
    }
    fflush(stdout);
    return failed ? 65 : 0;
  }
}
