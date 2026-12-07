"""Build the HAR flatbuffer from the exact X-CUBE-AI deployed parameters on leon."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

import flatbuffers
import numpy as np
import tflite as tf


def vec(builder, start, values, offsets=False):
    start(builder, len(values))
    put = builder.PrependUOffsetTRelative if offsets else builder.PrependInt32
    for v in reversed(values):
        put(v)
    return builder.EndVector()


def har_model(blob):
    b = flatbuffers.Builder(20000)
    def floats(offset, count):
        return np.frombuffer(blob, '<f4', count, offset)
    # Offsets and output-major strides are from har_ign_configure_weights and its tensors.
    lut = floats(1632, 256)
    dense = lut[np.frombuffer(blob, np.uint8, 2592, 2656)].astype('<f4')
    constants = [None, floats(0,384), floats(1536,24), dense,
                 floats(5248,12), floats(5296,60), floats(5536,5)]
    buffers = []
    for data in constants:
        payload = b.CreateByteVector(data.tobytes()) if data is not None else None
        tf.BufferStart(b)
        if payload is not None:
            tf.BufferAddData(b, payload)
        buffers.append(tf.BufferEnd(b))
    definitions = [('input',[1,24,3,1],0), ('conv weights',[24,16,1,1],1),
                   ('conv bias',[24],2), ('relu',[1,9,3,24],0), ('maxpool',[1,3,3,24],0),
                   ('dense1 weights',[12,216],3), ('dense1 bias',[12],4), ('dense1',[1,12],0),
                   ('dense2 weights',[5,12],5), ('dense2 bias',[5],6), ('logits',[1,5],0),
                   ('probabilities',[1,5],0)]
    tensors=[]
    for name, shape, buffer_index in definitions:
        label=b.CreateString(name)
        shape_vec=vec(b,tf.TensorStartShapeVector,shape)
        tf.TensorStart(b)
        tf.TensorAddName(b,label)
        tf.TensorAddShape(b,shape_vec)
        tf.TensorAddType(b,tf.TensorType.FLOAT32)
        tf.TensorAddBuffer(b,buffer_index)
        tensors.append(tf.TensorEnd(b))
    tf.Conv2DOptionsStart(b)
    tf.Conv2DOptionsAddPadding(b,tf.Padding.VALID)
    tf.Conv2DOptionsAddStrideW(b,1)
    tf.Conv2DOptionsAddStrideH(b,1)
    tf.Conv2DOptionsAddFusedActivationFunction(b,tf.ActivationFunctionType.RELU)
    conv=tf.Conv2DOptionsEnd(b)
    tf.Pool2DOptionsStart(b)
    tf.Pool2DOptionsAddPadding(b,tf.Padding.VALID)
    tf.Pool2DOptionsAddFilterWidth(b,1)
    tf.Pool2DOptionsAddFilterHeight(b,3)
    tf.Pool2DOptionsAddStrideW(b,1)
    tf.Pool2DOptionsAddStrideH(b,3)
    pool=tf.Pool2DOptionsEnd(b)
    tf.FullyConnectedOptionsStart(b)
    fc=tf.FullyConnectedOptionsEnd(b)
    tf.SoftmaxOptionsStart(b)
    tf.SoftmaxOptionsAddBeta(b,1.0)
    sm=tf.SoftmaxOptionsEnd(b)
    bo=tf.BuiltinOptions
    layout=[(0,[0,1,2],3,bo.Conv2DOptions,conv), (1,[3],4,bo.Pool2DOptions,pool),
            (2,[4,5,6],7,bo.FullyConnectedOptions,fc), (2,[7,8,9],10,bo.FullyConnectedOptions,fc),
            (3,[10],11,bo.SoftmaxOptions,sm)]
    operators=[]
    for code,ins,out,opts_type,opts in layout:
        iv=vec(b,tf.OperatorStartInputsVector,ins)
        ov=vec(b,tf.OperatorStartOutputsVector,[out])
        tf.OperatorStart(b)
        tf.OperatorAddOpcodeIndex(b,code)
        tf.OperatorAddInputs(b,iv)
        tf.OperatorAddOutputs(b,ov)
        tf.OperatorAddBuiltinOptionsType(b,opts_type)
        tf.OperatorAddBuiltinOptions(b,opts)
        operators.append(tf.OperatorEnd(b))
    tv=vec(b,tf.SubGraphStartTensorsVector,tensors,True)
    ov=vec(b,tf.SubGraphStartOperatorsVector,operators,True)
    iv=vec(b,tf.SubGraphStartInputsVector,[0])
    result=vec(b,tf.SubGraphStartOutputsVector,[11])
    tf.SubGraphStart(b)
    tf.SubGraphAddTensors(b,tv)
    tf.SubGraphAddOperators(b,ov)
    tf.SubGraphAddInputs(b,iv)
    tf.SubGraphAddOutputs(b,result)
    graph=tf.SubGraphEnd(b)
    op=tf.BuiltinOperator
    codes=[]
    for code in (op.CONV_2D,op.MAX_POOL_2D,op.FULLY_CONNECTED,op.SOFTMAX):
        tf.OperatorCodeStart(b)
        tf.OperatorCodeAddBuiltinCode(b,code)
        tf.OperatorCodeAddDeprecatedBuiltinCode(b,code)
        codes.append(tf.OperatorCodeEnd(b))
    codev=vec(b,tf.ModelStartOperatorCodesVector,codes,True)
    gv=vec(b,tf.ModelStartSubgraphsVector,[graph],True)
    bv=vec(b,tf.ModelStartBuffersVector,buffers,True)
    tf.ModelStart(b)
    tf.ModelAddVersion(b,3)
    tf.ModelAddOperatorCodes(b,codev)
    tf.ModelAddSubgraphs(b,gv)
    tf.ModelAddBuffers(b,bv)
    b.Finish(tf.ModelEnd(b),file_identifier=b'TFL3')
    return bytes(b.Output())


def main(base):
    src=base/'vendor/pack-verified/Projects/B-L475E-IOT01A/Applications/SENSING1/Src'
    models=base/'vendor/cross-v1'
    out=base/'build/f4-cross-v1/tflm-runtime'
    orig={'asc':'asc_keras_mod_93_int8.tflite','har_ign':'CNN_Ignatov_M_AST_preprocessing_24.h5'}
    signatures={}
    for name,filename in orig.items():
        signature=re.search(r'#define AI_\w+_MODEL_SIGNATURE\s+"([a-f0-9]+)"',(src/(name+'.c')).read_text()).group(1)
        assert hashlib.md5((models/filename).read_bytes()).hexdigest()==signature
        signatures[name]={'original':filename, 'st_signature':signature}
    weights=bytes(int(x,16) for x in re.findall(r'0x([0-9a-fA-F]{2})\b',(src/'har_ign_data.c').read_text()))
    assert len(weights)==5556
    (out/'har.tflite').write_bytes(har_model(weights))
    shutil.copyfile(str(models/orig['asc']),str(out/'asc.tflite'))
    asm=['.section .model_blobs,"a",%progbits']
    for kind in ('har','asc'):
        asm+=['.balign 16','.global f4_'+kind+'_model','f4_'+kind+'_model:', '.incbin "'+str(out/(kind+'.tflite'))+'"']
    (out/'model_blobs.S').write_text('\n'.join(asm)+'\n')
    signatures['har_ign']['deployed_weight_sha256']=hashlib.sha256(weights).hexdigest()
    signatures['har_ign']['representation']='FP32 with lossless expansion of the deployed 256-entry dense1 weight LUT'
    (out/'model-bindings.json').write_text(json.dumps(signatures,indent=2)+'\n')


if __name__=='__main__':
    main(Path(sys.argv[1]).resolve())
