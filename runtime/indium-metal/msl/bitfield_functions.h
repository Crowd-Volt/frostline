// Frostline 0BSD. MSL 4.1 section 6.4, Table 6.2.
// The zero/full-width branches avoid undefined shifts for defined MSL inputs.
namespace __msl_bits {
template<class T> struct unsigned_type;
template<> struct unsigned_type<char> { using type = unsigned char; };
template<> struct unsigned_type<signed char> { using type = unsigned char; };
template<> struct unsigned_type<unsigned char> { using type = unsigned char; };
#ifndef short
template<> struct unsigned_type<short> { using type = unsigned short; };
template<> struct unsigned_type<unsigned short> { using type = unsigned short; };
#endif
template<> struct unsigned_type<int> { using type = unsigned int; };
template<> struct unsigned_type<unsigned int> { using type = unsigned int; };
template<> struct unsigned_type<long> { using type = unsigned long; };
template<> struct unsigned_type<unsigned long> { using type = unsigned long; };
template<class T> FLMSL_INLINE T extract(T x, uint offset, uint count) {
  using U = typename unsigned_type<T>::type;
  constexpr uint width = sizeof(T) * 8;
  if (!count) return T(0);
  if (count >= width) return x;
  U bits = (__builtin_bit_cast(U, x) >> offset) & ((U(1) << count) - 1);
  if constexpr (__is_signed(T)) {
    U sign = U(1) << (count - 1);
    bits = (bits ^ sign) - sign;
  }
  return __builtin_bit_cast(T, bits);
}
template<class T> FLMSL_INLINE T insert(T base, T value, uint offset, uint count) {
  using U = typename unsigned_type<T>::type;
  constexpr uint width = sizeof(T) * 8;
  if (!count) return base;
  if (count >= width) return value;
  U mask = ((U(1) << count) - 1) << offset;
  U bits = (__builtin_bit_cast(U, base) & ~mask) | ((__builtin_bit_cast(U, value) << offset) & mask);
  return __builtin_bit_cast(T, bits);
}
}
namespace metal {
template<class T> FLMSL_INLINE T extract_bits(T x, uint offset, uint count) {
  return __msl_bits::extract(x, offset, count);
}
template<class T> FLMSL_INLINE T insert_bits(T base, T value, uint offset, uint count) {
  return __msl_bits::insert(base, value, offset, count);
}
}
