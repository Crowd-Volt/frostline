#include <cstdint>
#include <cstdio>
using uint = unsigned int;
#define FLMSL_INLINE inline
#include "../bitfield_functions.h"
template<class T> bool check() {
 using U = typename __msl_bits::unsigned_type<T>::type;
 constexpr uint width = sizeof(T)*8;
 uint64_t random = 0x123456789abcdef0ull;
 for (int sample=0;sample<100;++sample) {
  random = random*6364136223846793005ull+1;
  U base = U(random), value = U(random >> 17);
  for (uint offset=0;offset<=width;++offset) for(uint count=0;count<=width-offset;++count) {
   U extracted=0, inserted=base;
   for(uint j=0;j<count;++j) {
    extracted |= U((uint64_t(base) >> (offset+j)) & 1) << j;
    uint64_t bit = uint64_t(1) << (offset+j);
    inserted = U((uint64_t(inserted) & ~bit) | (((uint64_t(value)>>j)&1) << (offset+j)));
   }
   if constexpr (__is_signed(T)) {
    if (count && ((uint64_t(extracted) >> (count-1)) & 1))
     for(uint j=count;j<width;++j) extracted |= U(uint64_t(1)<<j);
   }
   U e = __builtin_bit_cast(U, metal::extract_bits(__builtin_bit_cast(T, base),offset,count));
   U i = __builtin_bit_cast(U, metal::insert_bits(__builtin_bit_cast(T, base),__builtin_bit_cast(T, value),offset,count));
   if(e != extracted || i != inserted) {
    std::fprintf(stderr,"width %u offset %u count %u\n",width,offset,count);return false;
   }
  }
 }
 return true;
}
int main() {
 return !(check<signed char>() && check<unsigned char>() && check<short>() && check<unsigned short>() &&
          check<int>() && check<unsigned int>() && check<long>() && check<unsigned long>());
}
