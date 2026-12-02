"""Present mpv's DXGI swap chain in a Win32 DirectComposition visual."""
import ctypes
from ctypes import wintypes
from uuid import UUID


_PTR = ctypes.c_void_p
_OUT = ctypes.POINTER(_PTR)
_IID_DEVICE = (ctypes.c_ubyte * 16).from_buffer_copy(
    UUID("c37ea93a-e7aa-450d-b16f-9746cb0407f3").bytes_le
)


def _call(obj, slot, result, argtypes, *args):
    table = ctypes.cast(obj, ctypes.POINTER(_OUT)).contents
    method = ctypes.WINFUNCTYPE(result, _PTR, *argtypes)(table[slot])
    return method(obj, *args)


def _check(result, operation):
    if result < 0:
        raise OSError(f"{operation} failed (HRESULT 0x{result & 0xffffffff:08x})")


class _SwapChainDesc(ctypes.Structure):
    # DXGI_SWAP_CHAIN_DESC. The first two fields of BufferDesc are the dimensions.
    _fields_ = [("width", wintypes.UINT), ("height", wintypes.UINT),
                ("refresh_rate", wintypes.UINT * 2), ("format", wintypes.UINT),
                ("scanline_ordering", wintypes.UINT), ("scaling", wintypes.UINT),
                ("sample_desc", wintypes.UINT * 2), ("buffer_usage", wintypes.UINT),
                ("buffer_count", wintypes.UINT), ("output_window", wintypes.HWND),
                ("windowed", wintypes.BOOL), ("swap_effect", wintypes.UINT),
                ("flags", wintypes.UINT)]


class CompositionTarget:
    def __init__(self, hwnd, *, shared_device=None):
        self.device = _PTR()
        self.target = _PTR()
        self.visual = _PTR()
        self._swapchain = None
        self._transform = None
        create = ctypes.windll.dcomp.DCompositionCreateDevice
        create.argtypes = [_PTR, _PTR, _OUT]
        create.restype = ctypes.c_long
        try:
            if shared_device is None:
                _check(create(None, _IID_DEVICE, ctypes.byref(self.device)),
                       "DCompositionCreateDevice")
            else:
                self.device = _PTR(shared_device.value)
                _call(self.device, 1, wintypes.ULONG, ())  # IUnknown::AddRef
            _check(_call(self.device, 6, ctypes.c_long, (wintypes.HWND, wintypes.BOOL, _OUT),
                         hwnd, True, ctypes.byref(self.target)), "CreateTargetForHwnd")
            _check(_call(self.device, 7, ctypes.c_long, (_OUT,), ctypes.byref(self.visual)),
                   "CreateVisual")
            _check(_call(self.target, 3, ctypes.c_long, (_PTR,), self.visual), "SetRoot")
        except OSError:
            self.close()
            raise

    def set_swapchain(self, swapchain):
        if swapchain == self._swapchain:
            return
        _check(_call(self.visual, 15, ctypes.c_long, (_PTR,), swapchain), "SetContent")
        self.commit()
        self._swapchain = swapchain

    def commit(self):
        _check(_call(self.device, 3, ctypes.c_long, ()), "Commit")

    def mirror_to(self, hwnd):
        mirror = CompositionTarget(hwnd, shared_device=self.device)
        try:
            mirror.set_swapchain(self._swapchain)
        except OSError:
            mirror.close()
            raise
        return mirror

    def set_transform(self, scale, x, y):
        values = (scale, x, y)
        if values == self._transform:
            return
        # IDCompositionVisual::SetTransform(const D2D_MATRIX_3X2_F&).
        matrix = (ctypes.c_float * 6)(scale, 0, 0, scale, x, y)
        _check(_call(self.visual, 8, ctypes.c_long,
                     (ctypes.POINTER(ctypes.c_float),), matrix), "SetTransform")
        self.commit()
        self._transform = values

    def present_state(self):
        """Return the attached DXGI swap chain's buffer dimensions and present count."""
        if self._swapchain is None:
            return None
        swapchain = _PTR(self._swapchain)
        desc = _SwapChainDesc()
        count = wintypes.UINT()
        if (_call(swapchain, 12, ctypes.c_long, (ctypes.POINTER(_SwapChainDesc),),
                  ctypes.byref(desc)) < 0
                or _call(swapchain, 17, ctypes.c_long, (ctypes.POINTER(wintypes.UINT),),
                         ctypes.byref(count)) < 0):
            return None
        return f"{desc.width}x{desc.height}", count.value

    def close(self):
        try:
            if self._swapchain is not None:
                self.set_swapchain(None)
        finally:
            for obj in (self.visual, self.target, self.device):
                if obj:
                    _call(obj, 2, wintypes.ULONG, ())  # IUnknown::Release
                    obj.value = None
