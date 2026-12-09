/*
 * InflictionKernel - minimaler WDM-Treiber fuer den Infliction Lab Mode.
 *
 * Protokoll (METHOD_BUFFERED, ein IOCTL):
 *   input : 44-Byte Header + optionale Nutzdaten
 *   output: 44-Byte Header + Antwortdaten
 *
 * Header (little endian):
 *   magic[4]="INF1", version u32, command u32, pid u32, size u32,
 *   address u64, value u64, status i32, reserved u32
 *
 * Kommandos:
 *   1 read            2 write          3 alloc
 *   4 free            5 protect        6 physical_read
 *
 * Der Treiber ist absichtlich klein und hat keine Evasion-, Hook- oder
 * Anti-Forensik-Funktionen.  Er laeuft nur, wenn er vom Bediener explizit
 * als Kernel-Dienst registriert und gestartet wurde.
 */
#include <ntifs.h>
#include <wdmsec.h>

#define INFLICTION_DEVICE_NAME   L"\\Device\\InflictionKernel"
#define INFLICTION_SYMLINK_NAME  L"\\DosDevices\\InflictionKernel"
#define INFLICTION_POOL_TAG      '1FLI'
#define INFLICTION_MAGIC         0x31464E49u /* "INF1" */
#define INFLICTION_VERSION       1u
#define INFLICTION_MAX_IO        (16u * 1024u * 1024u)
#define INFLICTION_IOCTL         CTL_CODE(FILE_DEVICE_UNKNOWN, 0x800, METHOD_BUFFERED, FILE_ANY_ACCESS)

#define CMD_READ                 1u
#define CMD_WRITE                2u
#define CMD_ALLOC                3u
#define CMD_FREE                 4u
#define CMD_PROTECT              5u
#define CMD_PHYSICAL_READ        6u

#pragma pack(push, 1)
typedef struct _INFLICTION_HEADER {
    UINT32 Magic;
    UINT32 Version;
    UINT32 Command;
    UINT32 ProcessId;
    UINT32 Size;
    UINT64 Address;
    UINT64 Value;
    INT32  Status;
    UINT32 Reserved;
} INFLICTION_HEADER, *PINFLICTION_HEADER;
#pragma pack(pop)

static NTSTATUS
InflictionCopyFromProcess(
    _In_ PEPROCESS Process,
    _In_ ULONG_PTR Address,
    _Out_writes_bytes_(Size) PVOID Buffer,
    _In_ SIZE_T Size
    )
{
    SIZE_T copied = 0;
    return MmCopyVirtualMemory(
        Process,
        (PVOID)Address,
        PsGetCurrentProcess(),
        Buffer,
        Size,
        KernelMode,
        &copied
    );
}

static NTSTATUS
InflictionCopyToProcess(
    _In_ PEPROCESS Process,
    _In_ ULONG_PTR Address,
    _In_reads_bytes_(Size) PVOID Buffer,
    _In_ SIZE_T Size
    )
{
    SIZE_T copied = 0;
    return MmCopyVirtualMemory(
        PsGetCurrentProcess(),
        Buffer,
        Process,
        (PVOID)Address,
        Size,
        KernelMode,
        &copied
    );
}

static NTSTATUS
InflictionOpenProcess(
    _In_ ULONG ProcessId,
    _Out_ PEPROCESS *Process
    )
{
    if (ProcessId == 0) {
        return STATUS_INVALID_PARAMETER;
    }
    return PsLookupProcessByProcessId((HANDLE)(ULONG_PTR)ProcessId, Process);
}

static NTSTATUS
InflictionHandleRead(
    _In_ PINFLICTION_HEADER Header,
    _Out_writes_bytes_(Header->Size) PVOID OutData
    )
{
    PEPROCESS process = NULL;
    NTSTATUS status;

    if (Header->Size == 0 || Header->Size > INFLICTION_MAX_IO) {
        return STATUS_INVALID_BUFFER_SIZE;
    }
    status = InflictionOpenProcess(Header->ProcessId, &process);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    status = InflictionCopyFromProcess(process, (ULONG_PTR)Header->Address, OutData, Header->Size);
    ObDereferenceObject(process);
    return status;
}

static NTSTATUS
InflictionHandleWrite(
    _In_ PINFLICTION_HEADER Header,
    _In_reads_bytes_(Header->Size) PVOID InData
    )
{
    PEPROCESS process = NULL;
    NTSTATUS status;

    if (Header->Size == 0 || Header->Size > INFLICTION_MAX_IO) {
        return STATUS_INVALID_BUFFER_SIZE;
    }
    status = InflictionOpenProcess(Header->ProcessId, &process);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    status = InflictionCopyToProcess(process, (ULONG_PTR)Header->Address, InData, Header->Size);
    ObDereferenceObject(process);
    return status;
}

static NTSTATUS
InflictionHandleAlloc(
    _In_ PINFLICTION_HEADER Header,
    _Out_writes_bytes_(sizeof(UINT64)) PVOID OutData
    )
{
    PEPROCESS process = NULL;
    KAPC_STATE apc;
    PVOID base = NULL;
    SIZE_T size = (SIZE_T)(Header->Value >> 32);
    ULONG protect = (ULONG)(Header->Value & 0xFFFFFFFFu);
    NTSTATUS status;

    if (size == 0 || size > INFLICTION_MAX_IO) {
        return STATUS_INVALID_BUFFER_SIZE;
    }
    status = InflictionOpenProcess(Header->ProcessId, &process);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    KeStackAttachProcess(process, &apc);
    status = ZwAllocateVirtualMemory(
        ZwCurrentProcess(), &base, 0, &size,
        MEM_COMMIT | MEM_RESERVE, protect
    );
    KeUnstackDetachProcess(&apc);
    ObDereferenceObject(process);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    *(UINT64 *)OutData = (UINT64)(ULONG_PTR)base;
    return STATUS_SUCCESS;
}

static NTSTATUS
InflictionHandleFree(
    _In_ PINFLICTION_HEADER Header
    )
{
    PEPROCESS process = NULL;
    KAPC_STATE apc;
    PVOID base = (PVOID)(ULONG_PTR)Header->Address;
    SIZE_T size = 0;
    NTSTATUS status;

    status = InflictionOpenProcess(Header->ProcessId, &process);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    KeStackAttachProcess(process, &apc);
    status = ZwFreeVirtualMemory(ZwCurrentProcess(), &base, &size, MEM_RELEASE);
    KeUnstackDetachProcess(&apc);
    ObDereferenceObject(process);
    return status;
}

static NTSTATUS
InflictionHandleProtect(
    _In_ PINFLICTION_HEADER Header
    )
{
    PEPROCESS process = NULL;
    KAPC_STATE apc;
    PVOID base = (PVOID)(ULONG_PTR)Header->Address;
    SIZE_T size = (SIZE_T)(Header->Value >> 32);
    ULONG protect = (ULONG)(Header->Value & 0xFFFFFFFFu);
    ULONG old_protect = 0;
    NTSTATUS status;

    if (size == 0) {
        return STATUS_INVALID_PARAMETER;
    }
    status = InflictionOpenProcess(Header->ProcessId, &process);
    if (!NT_SUCCESS(status)) {
        return status;
    }
    KeStackAttachProcess(process, &apc);
    status = ZwProtectVirtualMemory(
        ZwCurrentProcess(), &base, &size, protect, &old_protect
    );
    KeUnstackDetachProcess(&apc);
    ObDereferenceObject(process);
    return status;
}

static NTSTATUS
InflictionHandlePhysicalRead(
    _In_ PINFLICTION_HEADER Header,
    _Out_writes_bytes_(Header->Size) PVOID OutData
    )
{
    PHYSICAL_ADDRESS physical;
    PVOID mapped;

    if (Header->Size == 0 || Header->Size > INFLICTION_MAX_IO) {
        return STATUS_INVALID_BUFFER_SIZE;
    }
    physical.QuadPart = (LONGLONG)Header->Address;
    mapped = MmMapIoSpace(physical, Header->Size, MmNonCached);
    if (mapped == NULL) {
        return STATUS_INSUFFICIENT_RESOURCES;
    }
    RtlCopyMemory(OutData, mapped, Header->Size);
    MmUnmapIoSpace(mapped, Header->Size);
    return STATUS_SUCCESS;
}

static NTSTATUS
InflictionDeviceControl(
    _In_ PDEVICE_OBJECT DeviceObject,
    _In_ PIRP Irp
    )
{
    PIO_STACK_LOCATION stack;
    PINFLICTION_HEADER header;
    PVOID buffer;
    ULONG input_length;
    ULONG output_length;
    ULONG needed;
    NTSTATUS status = STATUS_SUCCESS;
    NTSTATUS operation_status = STATUS_SUCCESS;
    PVOID in_data = NULL;
    PVOID out_data = NULL;

    UNREFERENCED_PARAMETER(DeviceObject);

    stack = IoGetCurrentIrpStackLocation(Irp);
    if (stack->Parameters.DeviceIoControl.IoControlCode != INFLICTION_IOCTL) {
        status = STATUS_INVALID_DEVICE_REQUEST;
        goto complete;
    }
    buffer = Irp->AssociatedIrp.SystemBuffer;
    input_length = stack->Parameters.DeviceIoControl.InputBufferLength;
    output_length = stack->Parameters.DeviceIoControl.OutputBufferLength;
    if (buffer == NULL || input_length < sizeof(INFLICTION_HEADER)) {
        status = STATUS_BUFFER_TOO_SMALL;
        goto complete;
    }
    header = (PINFLICTION_HEADER)buffer;
    if (header->Magic != INFLICTION_MAGIC || header->Version != INFLICTION_VERSION) {
        status = STATUS_INVALID_PARAMETER;
        goto complete;
    }
    if (header->Size > INFLICTION_MAX_IO) {
        status = STATUS_INVALID_BUFFER_SIZE;
        goto complete;
    }
    if (input_length < sizeof(INFLICTION_HEADER) + header->Size) {
        status = STATUS_BUFFER_TOO_SMALL;
        goto complete;
    }
    needed = sizeof(INFLICTION_HEADER) + header->Size;
    if (output_length < needed) {
        status = STATUS_BUFFER_TOO_SMALL;
        goto complete;
    }
    in_data = (PVOID)((PUCHAR)buffer + sizeof(INFLICTION_HEADER));
    out_data = (PVOID)((PUCHAR)buffer + sizeof(INFLICTION_HEADER));

    switch (header->Command) {
    case CMD_READ:
        operation_status = InflictionHandleRead(header, out_data);
        break;
    case CMD_WRITE:
        operation_status = InflictionHandleWrite(header, in_data);
        break;
    case CMD_ALLOC:
        operation_status = InflictionHandleAlloc(header, out_data);
        if (NT_SUCCESS(operation_status)) {
            header->Size = sizeof(UINT64);
        }
        break;
    case CMD_FREE:
        operation_status = InflictionHandleFree(header);
        break;
    case CMD_PROTECT:
        operation_status = InflictionHandleProtect(header);
        break;
    case CMD_PHYSICAL_READ:
        operation_status = InflictionHandlePhysicalRead(header, out_data);
        break;
    default:
        operation_status = STATUS_INVALID_DEVICE_REQUEST;
        break;
    }

    header->Status = (INT32)operation_status;
    if (!NT_SUCCESS(operation_status)) {
        header->Size = 0;
    }
    Irp->IoStatus.Information = sizeof(INFLICTION_HEADER) + header->Size;

complete:
    Irp->IoStatus.Status = status;
    if (!NT_SUCCESS(status)) {
        Irp->IoStatus.Information = 0;
    }
    IoCompleteRequest(Irp, IO_NO_INCREMENT);
    return status;
}

static NTSTATUS
InflictionCreateClose(
    _In_ PDEVICE_OBJECT DeviceObject,
    _In_ PIRP Irp
    )
{
    UNREFERENCED_PARAMETER(DeviceObject);
    Irp->IoStatus.Status = STATUS_SUCCESS;
    Irp->IoStatus.Information = 0;
    IoCompleteRequest(Irp, IO_NO_INCREMENT);
    return STATUS_SUCCESS;
}

static VOID
InflictionUnload(
    _In_ PDRIVER_OBJECT DriverObject
    )
{
    UNICODE_STRING symlink;
    RtlInitUnicodeString(&symlink, INFLICTION_SYMLINK_NAME);
    IoDeleteSymbolicLink(&symlink);
    if (DriverObject->DeviceObject != NULL) {
        IoDeleteDevice(DriverObject->DeviceObject);
    }
}

NTSTATUS
DriverEntry(
    _In_ PDRIVER_OBJECT DriverObject,
    _In_ PUNICODE_STRING RegistryPath
    )
{
    UNICODE_STRING device_name;
    UNICODE_STRING symlink_name;
    PDEVICE_OBJECT device = NULL;
    NTSTATUS status;

    UNREFERENCED_PARAMETER(RegistryPath);

    RtlInitUnicodeString(&device_name, INFLICTION_DEVICE_NAME);
    RtlInitUnicodeString(&symlink_name, INFLICTION_SYMLINK_NAME);

    status = IoCreateDeviceSecure(
        DriverObject, 0, &device_name,
        FILE_DEVICE_UNKNOWN, FILE_DEVICE_SECURE_OPEN, FALSE,
        L"D:P(A;;GA;;;SY)(A;;GA;;;BA)",
        NULL, &device
    );
    if (!NT_SUCCESS(status)) {
        return status;
    }
    status = IoCreateSymbolicLink(&symlink_name, &device_name);
    if (!NT_SUCCESS(status)) {
        IoDeleteDevice(device);
        return status;
    }

    DriverObject->MajorFunction[IRP_MJ_CREATE] = InflictionCreateClose;
    DriverObject->MajorFunction[IRP_MJ_CLOSE] = InflictionCreateClose;
    DriverObject->MajorFunction[IRP_MJ_DEVICE_CONTROL] = InflictionDeviceControl;
    DriverObject->DriverUnload = InflictionUnload;

    device->Flags |= DO_BUFFERED_IO;
    device->Flags &= ~DO_DEVICE_INITIALIZING;
    return STATUS_SUCCESS;
}
